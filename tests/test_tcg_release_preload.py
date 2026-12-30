"""A TCG release catalogued before its launch must not stop the daily job."""
from __future__ import annotations

from datetime import UTC, datetime
import json
import shutil

import pytest
import requests

from test_tcg_daily_rollover_e2e import BOUNDARY, FIRST, REPO, SECOND, Client
from scripts import tcg_live_daily as daily
from scripts import tcg_live_latest_completed_job as completed
from scripts import tcg_live_provisional_current as provisional
from storage import tcg_private_set_layout as layout
from storage.tcg_private_current import latest_current
from storage.tcg_private_set_layout import latest_completed

OPEN = ("S1", "Current set", "2026-11-05T17:00:00Z")


def _catalog(path, version, *successor, current=OPEN):
    rows = [("S0", "Old set", "2026-10-01T17:00:00Z"), current, *successor]
    ends = [row[2] for row in rows[1:]] + [None]
    path.write_text(json.dumps({
        "catalog_version": version, "source": "synthetic QA",
        "releases": [
            {"code": code, "name": name, "release_datetime": start, "next_release_datetime": end,
             "is_current": end is None, "source": "synthetic QA", "catalog_version": version}
            for (code, name, start), end in zip(rows, ends)
        ],
    }), encoding="utf-8")


def _setup(tmp_path, monkeypatch):
    repo = tmp_path / "fixture-repo"
    (repo / "config").mkdir(parents=True)
    (repo / "data/reference").mkdir(parents=True)
    shutil.copyfile(REPO / "config/tcg.yaml", repo / "config/tcg.yaml")
    catalog = repo / "data/reference/ptcg_live_windows.json"
    _catalog(catalog, "fixture-v1")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(daily, "_git_revision", lambda root: "fixture-revision")
    monkeypatch.setattr(completed, "_git_revision", lambda root: "fixture-revision")
    monkeypatch.setattr(daily, "_catalog_for_current", lambda repo, job, catalog, *a: (catalog, False))

    def run(started, client=None):
        # The publisher re-reads the wall clock: keep it on the simulated day.
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return started
        monkeypatch.setattr(layout, "datetime", Clock)
        return daily.run_daily(repo_root=repo, work_root=tmp_path / "work",
                               sandbox_root=tmp_path / "sandbox",
                               acquisition_started_at=started, client=client or Client())
    return catalog, run, tmp_path / "sandbox/ranking"


def test_catalogued_successor_keeps_current_and_completed_running(tmp_path, monkeypatch):
    catalog, run, ranking = _setup(tmp_path, monkeypatch)
    run(FIRST)
    _catalog(catalog, "fixture-v2", ("S2", "New set", "2026-12-03T17:00:00Z"))

    report = run(SECOND)

    assert report["completed"]["action"] == "noop"
    assert report["current"]["action"] == "published_current"
    assert report["current"]["window"]["code"] == "S1"
    assert report["current"]["window"]["end"] == "2026-11-30T12:00:00Z"
    assert latest_completed(ranking)[1]["set"]["code"] == "S0"
    assert latest_current(ranking)[1]["window"]["catalog_version"] == "fixture-v2"


def test_catalogued_successor_takes_over_at_its_release(tmp_path, monkeypatch):
    catalog, run, ranking = _setup(tmp_path, monkeypatch)
    _catalog(catalog, "fixture-v2", ("S2", "New set", BOUNDARY))
    run(FIRST)

    report = run(SECOND)

    assert report["completed"]["action"] == "published_private"
    assert report["current"]["window"]["code"] == "S2"
    assert latest_completed(ranking)[1]["set"]["code"] == "S1"


@pytest.mark.parametrize("current", [
    ("S1", "Renamed set", "2026-11-05T17:00:00Z"),
    ("S1", "Current set", "2026-11-06T17:00:00Z"),
])
def test_changed_identity_of_the_open_window_still_stops(tmp_path, monkeypatch, current):
    catalog, run, _ = _setup(tmp_path, monkeypatch)
    run(FIRST)
    _catalog(catalog, "fixture-v2", current=current)

    with pytest.raises(Exception, match="lineage"):
        run(SECOND)


@pytest.mark.parametrize("announced,held", [
    ("2026-12-03T17:00:00Z", False),  # the catalogued successor itself
    ("2026-11-28T17:00:00Z", True),   # already effective and missing from the catalog
])
def test_boundary_announced_while_a_successor_is_catalogued(tmp_path, monkeypatch, announced, held):
    from official_release_observer import storage as observer_storage

    catalog, _, _ = _setup(tmp_path, monkeypatch)
    monkeypatch.undo()  # exercise the real boundary check
    monkeypatch.setattr(observer_storage, "ROOT", tmp_path / "observer")
    _catalog(catalog, "fixture-v2", ("S2", "New set", "2026-12-03T17:00:00Z"))
    candidate = {"expansion": "Announced", "state": "MACHINE_VERIFIED",
                 "accepted_exact_timestamp": announced, "provisional_identity": "announced",
                 "observation_ids": ["o1"]}
    for module in (daily, provisional):
        monkeypatch.setattr(module, "_matching_candidates", lambda *a: [dict(candidate)])
    report = tmp_path / "report.json"
    report.write_text("{}", encoding="utf-8")

    def check():
        return daily._catalog_for_current(
            catalog.parents[2], tmp_path / "work", catalog, SECOND, report, None)

    if held:
        with pytest.raises(daily.ProvisionalGateError):
            check()
    else:
        assert check() == (catalog, False)


class Released(Client):
    """Client that has no tournament played in the new release yet."""
    def __init__(self):
        super().__init__()
        del self.details["t-new"]


def test_release_day_without_tournaments_waits(tmp_path, monkeypatch):
    catalog, run, ranking = _setup(tmp_path, monkeypatch)
    _catalog(catalog, "fixture-v2", ("S2", "New set", BOUNDARY))
    run(FIRST)

    report = run(SECOND, client=Released())

    assert report["current"]["action"] == "NO_ELIGIBLE_DATA"
    assert report["completed"]["action"] == "published_private"
    assert latest_current(ranking)[1]["window"]["code"] == "S1"
    assert daily.exit_code(report) == 0


@pytest.mark.parametrize("failure", ["NO_ELIGIBLE_DATA", "INSUFFICIENT_RANKING_DATA"])
def test_missing_data_after_a_first_ranking_is_an_error(tmp_path, monkeypatch, failure):
    catalog, run, ranking = _setup(tmp_path, monkeypatch)
    run(FIRST)
    before = latest_current(ranking)[1]
    client = Client()
    if failure == "NO_ELIGIBLE_DATA":
        client.details = {"t-old": client.details["t-old"]}
        known = client.get_tournament_details

        def removed_from_source(tid, **kwargs):
            if tid in client.details:
                return known(tid, **kwargs)
            response = requests.Response()
            response.status_code = 404
            raise requests.HTTPError(response=response)

        client.get_tournament_details = removed_from_source
    else:
        def unrankable(**kwargs):
            raise daily.InsufficientRankingDataError("fixture")
        monkeypatch.setattr(daily, "run_deck_ranking", unrankable)
        monkeypatch.setattr(completed, "run_deck_ranking", unrankable)

    report = run(SECOND, client=client)

    assert report["current"]["action"] == "HOLD_CURRENT_DATA"
    assert report["current"]["staged"]["action"] == failure
    assert latest_current(ranking)[1] == before
    assert daily.exit_code(report) == 1


def test_waiting_for_the_first_ranking_is_not_an_error(tmp_path, monkeypatch):
    _, run, ranking = _setup(tmp_path, monkeypatch)
    client = Client()
    client.details = {"t-old": client.details["t-old"]}

    report = run(FIRST, client=client)

    assert report["current"]["action"] == "NO_ELIGIBLE_DATA"
    assert latest_current(ranking) is None
    assert daily.exit_code(report) == 0
