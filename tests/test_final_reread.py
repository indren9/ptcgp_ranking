"""Raw read before the 72h horizon is read once more after it, then kept."""
from __future__ import annotations

from datetime import timedelta
import json

import pytest

from sources.limitless.tournament_api.raw_store import ImmutableRawStore
from tests.test_b11_rf1_live_freshness import (
    RUN_AT, StabilityClient, _details, _discovery_row, _pairings, _standings,
)
from tests.test_incremental_reads import _Killed, _requests, _run

YOUNG = RUN_AT - timedelta(hours=10)
LATER = RUN_AT + timedelta(days=4)
KINDS = ("details", "standings", "pairings")


def _client(*ids, winner=None):
    ids = ids or ("a",)
    return StabilityClient(
        [_discovery_row(t, YOUNG) for t in ids],
        details={t: _details(t, YOUNG) for t in ids},
        standings={t: _standings(t) for t in ids},
        pairings={t: _pairings(t, winner=winner and f"{t}-{winner}") for t in ids},
    )


def _all(tid):
    return [(kind, tid) for kind in KINDS]


def test_early_read_is_read_once_more_even_if_nothing_changed(tmp_path):
    first = _run(tmp_path, _client(), "one")

    client = _client()
    final = _run(tmp_path, client, "final", at=LATER)
    assert _requests(client) == _all("a")
    assert final.diagnostics["tournaments_final_reread"] == 1
    assert final.diagnostics["contract_hashes"] == first.diagnostics["contract_hashes"]

    client = _client()
    _run(tmp_path, client, "after", at=LATER + timedelta(days=1))
    assert _requests(client) == []


def test_correction_is_picked_up_by_the_final_read(tmp_path):
    first = _run(tmp_path, _client(), "one")
    final = _run(tmp_path, _client(winner="p2"), "final", at=LATER)
    assert final.diagnostics["contract_hashes"] != first.diagnostics["contract_hashes"]


@pytest.mark.parametrize("answer", ["error", "empty"])
def test_failed_final_read_keeps_the_raw_and_is_retried(tmp_path, answer):
    first = _run(tmp_path, _client(), "one")

    broken = _client()
    if answer == "error":
        def boom(tid, **kwargs):
            raise OSError("unreachable")
        broken.get_tournament_pairings = boom
    else:
        broken.pairings["a"] = []
    failed = _run(tmp_path, broken, "failed", at=LATER)

    assert failed.manifest.selection == first.manifest.selection
    assert failed.diagnostics["contract_hashes"] == first.diagnostics["contract_hashes"]
    assert failed.diagnostics["final_reread_failures"] == ["a"]
    assert failed.diagnostics["tournaments_final_reread"] == 0

    again = _client()
    _run(tmp_path, again, "retry", at=LATER + timedelta(days=1))
    assert _requests(again) == _all("a")


def test_interrupted_backlog_resumes_where_it_stopped(tmp_path):
    _run(tmp_path, _client("a", "b", "c"), "one")

    dying = _client("a", "b", "c")
    real = dying.get_tournament_details

    def stop_at_b(tid, **kwargs):
        if tid == "b":
            raise _Killed
        return real(tid, **kwargs)

    dying.get_tournament_details = stop_at_b
    with pytest.raises(_Killed):
        _run(tmp_path, dying, "interrupted", at=LATER)

    again = _client("a", "b", "c")
    _run(tmp_path, again, "resumed", at=LATER + timedelta(hours=1))
    assert _requests(again) == _all("b") + _all("c")


def test_store_without_dates_uses_the_runs_as_evidence(tmp_path):
    _run(tmp_path, _client(), "one")
    _run(tmp_path, _client(), "final", at=LATER)
    # As in a restored store: no observation time beside the snapshot.
    folder = tmp_path / "tournaments" / "a"
    (folder / "observed.json").unlink()
    pointer = json.loads((folder / "latest.json").read_text())
    (folder / "latest.json").write_text(json.dumps({"snapshot_id": pointer["snapshot_id"]}))
    assert ImmutableRawStore(tmp_path).observed_at("a", pointer["snapshot_id"]) is None

    client = _client()
    _run(tmp_path, client, "after", at=LATER + timedelta(days=1))
    assert _requests(client) == []
