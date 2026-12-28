"""Data already acquired and settled is not requested again."""
from __future__ import annotations

from datetime import timedelta

import pytest

from pipelines.limitless_api_acquisition import run_limitless_api_acquisition
from sources.limitless.tournament_api.client import LimitlessTournamentApiClient
from tests.test_b11_rf1_live_freshness import (
    RF1_CATALOG, RUN_AT, StabilityClient,
    _details, _discovery_row, _pairings, _standings, _z,
)

OLD = RUN_AT - timedelta(days=10)


def _client(*excluded, dates=None, private=True):
    ids = ("kept", *excluded)
    dates = dates or {}
    rows = [_discovery_row(t, dates.get(t, OLD)) for t in ids]
    details = {t: _details(t, dates.get(t, OLD)) for t in ids}
    for tid in excluded:
        details[tid]["isPublic"] = not private
    return StabilityClient(rows, details=details,
                           standings={t: _standings(t) for t in ids},
                           pairings={t: _pairings(t) for t in ids})


def _run(root, client, run_id, *, at=RUN_AT):
    return run_limitless_api_acquisition(
        game="POCKET", format="STANDARD", set_mode="code", set_code="B4",
        acquisition_started_at=at, execution_mode="live", raw_store_root=root,
        release_catalog=RF1_CATALOG, client=client, cache_ttl_min=0, run_id=run_id,
        software_git_revision="incremental-test", discovery_page_size=200,
        now_fn=lambda: at + timedelta(minutes=5),
    )


def _requests(client):
    return [call[:2] for call in client.calls if call[0] != "discovery"]


def test_second_run_requests_nothing_that_is_settled(tmp_path):
    first = _run(tmp_path, _client("private-a", "private-b"), "one")
    again = _client("private-a", "private-b")
    second = _run(tmp_path, again, "two", at=RUN_AT + timedelta(days=1))

    assert _requests(again) == []
    assert second.diagnostics["settled_details_reused"] == 2
    assert second.manifest.selection == first.manifest.selection
    assert second.diagnostics["contract_hashes"] == first.diagnostics["contract_hashes"]


def test_details_seen_while_young_are_read_once_more_then_kept(tmp_path):
    dates = {"private-a": RUN_AT - timedelta(hours=10)}
    _run(tmp_path, _client("private-a", dates=dates), "one")

    calls = []
    for day in (1, 4, 5):
        client = _client("private-a", dates=dates)
        _run(tmp_path, client, f"day{day}", at=RUN_AT + timedelta(days=day))
        calls.append(_requests(client))

    read = [("details", "private-a")]
    assert calls == [read, read, []]


def test_old_exclusion_never_survives_a_change(tmp_path):
    _run(tmp_path, _client("late"), "one")

    # The organizer changes the listing: read the details again.
    moved = _client("late")
    moved.discovery[1]["date"] = _z(OLD + timedelta(hours=1))
    _run(tmp_path, moved, "two")
    assert _requests(moved) == [("details", "late")]


def test_cached_details_are_judged_by_current_criteria(tmp_path):
    _run(tmp_path, _client("open"), "one")
    client = _client("open", private=False)
    # Same stored details, but criteria that now accept them.
    from acquisition.scope import EligibilityPolicy
    lenient = EligibilityPolicy(
        policy_id="lenient", game="POCKET", allowed_formats=("STANDARD",),
        require_public=False, require_online=True, require_decklists=True,
        allowed_platforms=("PTCGP",),
    )
    result = run_limitless_api_acquisition(
        game="POCKET", format="STANDARD", set_mode="code", set_code="B4",
        acquisition_started_at=RUN_AT, execution_mode="live", raw_store_root=tmp_path,
        release_catalog=RF1_CATALOG, client=client, cache_ttl_min=0, run_id="two",
        software_git_revision="incremental-test", discovery_page_size=200,
        eligibility=lenient, now_fn=lambda: RUN_AT + timedelta(minutes=5),
    )

    assert "open" in result.manifest.selection.tournament_ids
    assert ("standings", "open") in _requests(client)


class _Killed(BaseException):
    """The process dies: nothing in the pipeline may swallow it."""


@pytest.mark.parametrize("kind, at_call", [("details", 3), ("pairings", 2), ("standings", 3)])
def test_resume_after_interruption_repeats_only_what_was_in_flight(tmp_path, kind, at_call):
    ids = ("a", "b", "c", "d")

    def client():
        return StabilityClient(
            [_discovery_row(t, OLD) for t in ids],
            details={t: _details(t, OLD) for t in ids},
            standings={t: _standings(t) for t in ids},
            pairings={t: _pairings(t) for t in ids},
        )

    first = client()
    real = getattr(first, f"get_tournament_{kind}")
    seen = []

    def dying(tid, **kwargs):
        seen.append(tid)
        if len(seen) == at_call:
            raise _Killed
        return real(tid, **kwargs)

    setattr(first, f"get_tournament_{kind}", dying)
    with pytest.raises(_Killed):
        _run(tmp_path / "store", first, "interrupted")
    done = set(_requests(first))

    again = client()
    resumed = _run(tmp_path / "store", again, "resumed")
    repeated = done & set(_requests(again))

    # Standings and pairings are stored together: only the tournament that was
    # in flight between the two is read twice.
    assert repeated == ({("standings", "b")} if kind == "pairings" else set())
    clean = _run(tmp_path / "clean", client(), "clean")
    assert resumed.manifest.selection == clean.manifest.selection
    assert resumed.diagnostics["contract_hashes"] == clean.diagnostics["contract_hashes"]


def test_reused_details_keep_their_observation_time(tmp_path):
    first = _client(private=False)
    first.get_tournament_standings = lambda tid, **kw: (_ for _ in ()).throw(_Killed())
    with pytest.raises(_Killed):
        _run(tmp_path, first, "interrupted")

    later = RUN_AT + timedelta(days=1)
    result = _run(tmp_path, _client(private=False), "resumed", at=later)
    at = {r.payload_type: r.fetched_at for r in result.manifest.raw.snapshot_refs
          if r.tournament_id == "kept"}
    assert at["details"] == RUN_AT + timedelta(minutes=5)
    assert at["standings"] == at["pairings"] == later + timedelta(minutes=5)


class _Pages(LimitlessTournamentApiClient):
    def __init__(self, dates, page_size=2):
        self.rows = [{"id": str(i), "date": d} for i, d in enumerate(dates)]
        self.size, self.pages = page_size, 0

    def _request_json(self, path, *, params, use_cache):
        self.pages += 1
        first = (params["page"] - 1) * self.size
        return self.rows[first:first + self.size]


def _pages_read(days):
    dates = [_z(RUN_AT - timedelta(days=d)) for d in days]
    client = _Pages(dates)
    client.list_tournaments(page_size=2, max_pages=10, stop_before=RUN_AT - timedelta(days=5))
    return client.pages


def test_listing_stops_after_a_whole_page_before_the_scope():
    # Page 3 straddles the start, page 4 is entirely older: stop there.
    assert _pages_read([0, 1, 2, 3, 4, 6, 7, 8, 9, 10, 11, 12]) == 4


def test_listing_is_read_in_full_when_order_is_not_proven():
    assert _pages_read([0, 2, 1, 3, 6, 7, 8, 9]) == 5
