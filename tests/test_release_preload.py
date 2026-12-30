from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import logging

import pytest
import yaml

from cli import deck_ranking as cli
from domain.expansions import Expansion
from pipelines import deck_ranking as production
from scripts.automatic_completed_meta_rollover import derive_release_window
from sources.limitless.tournament_api.release_catalog import (
    follow_listed_sets,
    load_release_catalog_snapshot,
)
from storage.paths import init_paths
from storage.routing import dest_for_key

LAUNCH = datetime(2026, 9, 10, 1, tzinfo=UTC)


def _z(value):
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _catalog(tmp_path, launch=LAUNCH):
    version = "preload-test"
    rows = [
        ("A1", "Old", datetime(2026, 8, 1, 1, tzinfo=UTC), launch),
        ("A2", "New", launch, None),
    ]
    path = tmp_path / "releases.json"
    path.write_text(json.dumps({
        "catalog_version": version,
        "source": "test",
        "releases": [
            {"code": code, "name": name, "release_datetime": _z(start),
             "next_release_datetime": None if end is None else _z(end),
             "is_current": end is None}
            for code, name, start, end in rows
        ],
    }), encoding="utf-8")
    return path


def _config(catalog, raw):
    return {
        "source": {
            "provider": "limitless", "game": "POCKET", "acquisition": "tournament_api",
            "format": {"mode": "code", "code": "standard"},
            "tournament_api": {"release_catalog": str(catalog), "raw_store_root": str(raw)},
        },
        "scraping": {"decks_url": "https://play.limitlesstcg.com/decks?game=POCKET&format=standard",
                     "set": {"mode": "auto", "code": ""}},
        "publication": {"onedrive": {"enabled": False}},
    }


def _select(monkeypatch, tmp_path, *, started, label="A1"):
    cfg = _config(_catalog(tmp_path), tmp_path / "raw")
    monkeypatch.setattr(production, "ensure_catalog_fresh",
                        lambda *a, **k: [Expansion(code=label, name=label, is_current=True)])
    prepared = production._prepare_live_catalog_context(
        base=tmp_path, cfg=cfg, paths=init_paths(tmp_path, cfg), acquisition_started_at=started)
    scope = production._api_resolved_scope_from_config(
        base=tmp_path, cfg=prepared, acquisition_started_at=started)
    return prepared, scope


def _manifest(tmp_path, acquired):
    run = tmp_path / "raw" / "runs" / "r1"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text(json.dumps({
        "acquisition_started_at": _z(acquired),
        "scope": {"game": "POCKET", "set_code": "A1", "end": _z(LAUNCH)},
    }), encoding="utf-8")


def test_catalogued_successor_does_not_block_before_launch(monkeypatch, tmp_path):
    started = LAUNCH - timedelta(days=5)
    prepared, scope = _select(monkeypatch, tmp_path, started=started)
    assert (scope.set_code, scope.end_datetime) == ("A1", started)
    expansion, _, _, _ = production._api_catalog_context(
        base=tmp_path, cfg=prepared, acquisition_started_at=started)
    assert expansion.is_current


def test_no_new_meta_until_limitless_lists_it(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="ptcgp")
    started = LAUNCH + timedelta(days=3)
    _, scope = _select(monkeypatch, tmp_path, started=started, label="A1")
    assert (scope.set_code, scope.end_datetime) == ("A1", started)
    assert "CATALOG_LABEL_LAG" in caplog.text


def test_new_release_is_ranked_once_limitless_lists_it(monkeypatch, tmp_path):
    cfg = _config(_catalog(tmp_path), tmp_path / "raw")
    monkeypatch.setattr(production, "ensure_catalog_fresh", lambda *a, **k: [
        Expansion(code="A2", name="New", is_current=True), Expansion(code="A1", name="Old")])
    started = LAUNCH + timedelta(minutes=1)
    prepared = production._prepare_live_catalog_context(
        base=tmp_path, cfg=cfg, paths=init_paths(tmp_path, cfg), acquisition_started_at=started)
    scope = production._api_resolved_scope_from_config(
        base=tmp_path, cfg=prepared, acquisition_started_at=started)
    assert (scope.set_code, scope.start_datetime) == ("A2", LAUNCH)


def test_reprint_without_a_meta_does_not_close_the_previous_window():
    catalog = load_release_catalog_snapshot("data/reference/pocket_releases.json")
    listed = [r.code for r in catalog.releases if r.code not in {"A4b", "B4b"}]
    by_code = {r.code: r for r in follow_listed_sets(catalog, listed).releases}
    assert "B4b" not in by_code and "A4b" not in by_code
    assert by_code["B4a"].next_release_datetime == by_code["C1"].release_datetime
    assert by_code["A4a"].next_release_datetime == by_code["B1"].release_datetime
    plan = {"current_set": {"code": "C1"}, "completed_set": {"code": "B4a"}}
    window = derive_release_window(plan, "data/reference/pocket_releases.json", listed)
    assert window.end == _z(by_code["C1"].release_datetime)


def test_label_unknown_to_the_catalog_still_stops(monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="canonical release window"):
        _select(monkeypatch, tmp_path, started=LAUNCH + timedelta(days=1), label="A3")


def _attempts(monkeypatch, tmp_path, error):
    """Drive the public entry point with a stand-in pipeline that fails once."""
    seen = []
    catalog = load_release_catalog_snapshot(_catalog(tmp_path))

    def once(*, launch, **kwargs):
        seen.append(dict(launch))
        if not launch:
            previous, new = catalog.releases
            launch.update(new=new, previous=previous, raw_root=tmp_path / "raw")
            raise error
        return "previous ranking"

    monkeypatch.setattr(production, "_run_deck_ranking", once)
    return seen


SPARSE = production.InsufficientRankingDataError("T0=0")


@pytest.mark.parametrize("acquired", [None, LAUNCH + timedelta(hours=8)])
def test_unrankable_new_release_completes_the_previous_window(monkeypatch, tmp_path, acquired):
    if acquired:
        _manifest(tmp_path, acquired)
    seen = _attempts(monkeypatch, tmp_path, SPARSE)
    assert production.run_deck_ranking() == "previous ranking"
    assert seen == [{}, {"use_previous": True}]


def test_complete_previous_window_means_awaiting_data(monkeypatch, tmp_path):
    _manifest(tmp_path, LAUNCH + timedelta(hours=73))
    _attempts(monkeypatch, tmp_path, SPARSE)
    with pytest.raises(production.AwaitingTournamentData):
        production.run_deck_ranking()


@pytest.mark.parametrize("error", [ConnectionError("down"), ValueError("bug"), RuntimeError("api")])
def test_real_failures_stay_failures(monkeypatch, tmp_path, error):
    seen = _attempts(monkeypatch, tmp_path, error)
    with pytest.raises(type(error)):
        production.run_deck_ranking()
    assert len(seen) == 1


def test_previous_window_is_selected_on_the_retry(monkeypatch, tmp_path):
    cfg = _config(_catalog(tmp_path), tmp_path / "raw")
    monkeypatch.setattr(production, "ensure_catalog_fresh",
                        lambda *a, **k: [
        Expansion(code="A2", name="A2", is_current=True), Expansion(code="A1", name="A1")])
    launch = {"use_previous": True}
    prepared = production._prepare_live_catalog_context(
        base=tmp_path, cfg=cfg, paths=init_paths(tmp_path, cfg),
        acquisition_started_at=LAUNCH + timedelta(days=1), launch=launch)
    assert production._api_set_params(prepared) == ("code", "A1")


def test_awaiting_data_exits_cleanly(monkeypatch, caplog):
    def waiting(**kwargs):
        raise production.AwaitingTournamentData("A2 has 3 of 15 tournaments")

    monkeypatch.setattr(cli, "run_deck_ranking", waiting)
    caplog.set_level(logging.WARNING)
    assert cli.main(["run"]) == 0
    assert "ATTESA_DATI" in caplog.text


@pytest.mark.parametrize("already_ranked", [False, True])
def test_fallback_ends_once_the_new_release_has_a_ranking(monkeypatch, tmp_path, already_ranked):
    """Real pipeline wiring; only discovery metadata and acquisition are stubbed."""
    now = datetime.now(UTC).replace(microsecond=0)
    cfg = _config(_catalog(tmp_path, launch=now - timedelta(days=1)), tmp_path / "raw")
    config_path = tmp_path / "pocket.yaml"
    config_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    monkeypatch.setattr(production, "ensure_catalog_fresh",
                        lambda *a, **k: [
        Expansion(code="A2", name="New", is_current=True), Expansion(code="A1", name="Old")])
    attempted = []

    def acquire(*, cfg, **kwargs):
        attempted.append(production._api_set_params(cfg)[1])
        raise production.InsufficientRankingDataError("sparse or empty")

    if already_ranked:
        exp = Expansion(code="A2", name="New", is_current=True)
        paths = init_paths(tmp_path, cfg, source_url=cfg["scraping"]["decks_url"])
        folder = dest_for_key(paths, key="mars_ranking", exp=exp)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "mars_ranking_latest.csv").write_text("Rank,Deck\n", encoding="utf-8")

    monkeypatch.setattr(production, "_run_tournament_api_acquisition_for_production", acquire)

    with pytest.raises(production.InsufficientRankingDataError):
        production.run_deck_ranking(base_dir=tmp_path, config_path=config_path, configure_logs=False)

    assert attempted == (["A2"] if already_ranked else ["A2", "A1"])


def test_completed_meta_is_not_published_before_the_successor_launches(tmp_path):
    catalog = _catalog(tmp_path, launch=datetime.now(UTC).replace(microsecond=0) + timedelta(days=5))
    plan = {"current_set": {"code": "A2"}, "completed_set": {"code": "A1"}}
    with pytest.raises(ValueError, match="not released yet"):
        derive_release_window(plan, catalog)
