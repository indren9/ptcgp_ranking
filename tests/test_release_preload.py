from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import logging

import pytest

from acquisition.scope import EligibilityPolicy, ScopePolicy
from cli import deck_ranking as cli
from domain.expansions import Expansion
from pipelines import deck_ranking as production
from scripts.automatic_completed_meta_rollover import derive_release_window
from storage.paths import init_paths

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


def _config(catalog, raw, minimum=15):
    return {
        "source": {
            "provider": "limitless", "game": "POCKET", "acquisition": "tournament_api",
            "format": {"mode": "code", "code": "standard"},
            "tournament_api": {"release_catalog": str(catalog), "raw_store_root": str(raw),
                               "new_release_min_tournaments": minimum},
        },
        "scraping": {"decks_url": "https://play.limitlesstcg.com/decks?game=POCKET&format=standard",
                     "set": {"mode": "auto", "code": ""}},
        "publication": {"onedrive": {"enabled": False}},
    }


def _select(monkeypatch, tmp_path, *, started, listed=0, label="A1", minimum=15):
    cfg = _config(_catalog(tmp_path), tmp_path / "raw", minimum)
    monkeypatch.setattr(production, "ensure_catalog_fresh",
                        lambda *a, **k: [Expansion(code=label, name=label, is_current=True)])
    monkeypatch.setattr(production, "_count_eligible_tournaments", lambda *a, **k: listed)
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


def test_enough_tournaments_switch_even_if_the_label_lags(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="ptcgp")
    started = LAUNCH + timedelta(days=3)
    _, scope = _select(monkeypatch, tmp_path, started=started, listed=15)
    assert (scope.set_code, scope.start_datetime, scope.end_datetime) == ("A2", LAUNCH, started)
    assert "CATALOG_LABEL_LAG" in caplog.text


@pytest.mark.parametrize("acquired", [None, LAUNCH + timedelta(hours=8)])
def test_too_few_tournaments_complete_the_previous_window(monkeypatch, tmp_path, acquired):
    if acquired:
        _manifest(tmp_path, acquired)
    _, scope = _select(monkeypatch, tmp_path, started=LAUNCH + timedelta(days=1), listed=3)
    assert (scope.set_code, scope.end_datetime) == ("A1", LAUNCH)


def test_complete_previous_window_means_awaiting_data(monkeypatch, tmp_path):
    _manifest(tmp_path, LAUNCH + timedelta(hours=73))
    with pytest.raises(production.AwaitingTournamentData):
        _select(monkeypatch, tmp_path, started=LAUNCH + timedelta(days=4), listed=3)


def test_zero_minimum_disables_the_wait(monkeypatch, tmp_path):
    _, scope = _select(monkeypatch, tmp_path, started=LAUNCH + timedelta(days=1), minimum=0)
    assert scope.set_code == "A2"


def test_label_unknown_to_the_catalog_still_stops(monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="canonical release window"):
        _select(monkeypatch, tmp_path, started=LAUNCH + timedelta(days=1), label="A3")


def _count(monkeypatch, rows, minimum):
    requested = []

    class Client:
        def __init__(self, **kwargs): pass
        def close(self): pass
        def list_tournaments(self, **kwargs):
            return [{"id": tid, "date": _z(date)} for tid, date, _ in rows]

        def get_tournament_details(self, tid, **kwargs):
            requested.append(tid)
            date, fmt = next((d, f) for i, d, f in rows if i == tid)
            return {"id": tid, "game": "POCKET", "format": fmt, "date": _z(date),
                    "isPublic": True, "decklists": True}

    monkeypatch.setattr(production, "LimitlessTournamentApiClient", Client)
    scope = ScopePolicy(
        policy_id="t", game="POCKET", format="STANDARD", set_code="A2", set_name="New",
        start_datetime=LAUNCH, end_datetime=LAUNCH + timedelta(days=1), catalog_version="t")
    count = production._count_eligible_tournaments(
        {}, eligibility=EligibilityPolicy(game="POCKET"), scope=scope, minimum=minimum)
    return count, requested


def test_count_uses_acquisition_eligibility_and_window(monkeypatch):
    hour = timedelta(hours=1)
    rows = [("future", LAUNCH + timedelta(days=3), "STANDARD"),
            ("custom", LAUNCH + 3 * hour, "CUSTOM"),
            ("ok", LAUNCH + 2 * hour, "STANDARD"),
            ("unset", LAUNCH + hour, None),
            ("before", LAUNCH - hour, "STANDARD")]
    assert _count(monkeypatch, rows, 10) == (2, ["custom", "ok", "unset"])
    assert _count(monkeypatch, rows, 1) == (1, ["custom", "ok"])


def test_earlier_run_with_enough_tournaments_skips_the_count(monkeypatch, tmp_path):
    run = tmp_path / "raw" / "runs" / "r2"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text(json.dumps({
        "scope": {"game": "POCKET", "set_code": "A2"}, "selection": {"included_count": 15},
    }), encoding="utf-8")
    _, scope = _select(monkeypatch, tmp_path, started=LAUNCH + timedelta(days=30), listed=0)
    assert scope.set_code == "A2"


def test_awaiting_data_exits_cleanly(monkeypatch, caplog):
    def waiting(**kwargs):
        raise production.AwaitingTournamentData("A2 has 3 of 15 tournaments")

    monkeypatch.setattr(cli, "run_deck_ranking", waiting)
    caplog.set_level(logging.WARNING)
    assert cli.main(["run"]) == 0
    assert "ATTESA_DATI" in caplog.text


def test_completed_meta_is_not_published_before_the_successor_launches(tmp_path):
    catalog = _catalog(tmp_path, launch=datetime.now(UTC).replace(microsecond=0) + timedelta(days=5))
    plan = {"current_set": {"code": "A2"}, "completed_set": {"code": "A1"}}
    with pytest.raises(ValueError, match="not released yet"):
        derive_release_window(plan, catalog)
