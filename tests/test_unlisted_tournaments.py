"""A saved tournament skipped by the paged listing is asked for by id."""
from __future__ import annotations

from datetime import timedelta

import pytest
import requests

from tests.test_b11_rf1_live_freshness import (
    RUN_AT, StabilityClient, _details, _discovery_row, _pairings, _standings,
)
from tests.test_incremental_reads import _run

OLD = RUN_AT - timedelta(days=10)
YOUNG = RUN_AT - timedelta(hours=10)
NEXT = RUN_AT + timedelta(hours=1)


def _client(when, listed=("a", "b")):
    return StabilityClient(
        [_discovery_row(t, when) for t in listed],
        details={t: _details(t, when) for t in ("a", "b")},
        standings={t: _standings(t) for t in ("a", "b")},
        pairings={t: _pairings(t) for t in ("a", "b")},
    )


def _failing(client, status, body=b""):
    def fail(tid, **kwargs):
        if status is None:
            raise requests.ConnectionError("unreachable")
        response = requests.Response()
        response.status_code = status
        response._content = body
        raise requests.HTTPError(response=response)

    client.get_tournament_details = fail
    return client


@pytest.mark.parametrize("when", [OLD, YOUNG])
def test_skipped_tournament_stays_in_the_ranking(tmp_path, when):
    first = _run(tmp_path, _client(when), "one")
    again = _run(tmp_path, _client(when, listed=("a",)), "skipped", at=NEXT)
    assert again.manifest.selection == first.manifest.selection
    assert again.diagnostics["contract_hashes"] == first.diagnostics["contract_hashes"]
    assert again.diagnostics["unlisted_kept"] == ["b"]


@pytest.mark.parametrize("when", [OLD, YOUNG])
@pytest.mark.parametrize("status", [None, 400, 500, 429])
def test_network_failure_is_not_a_removal(tmp_path, when, status):
    first = _run(tmp_path, _client(when), "one")
    client = _failing(_client(when, listed=("a",)), status)
    if when == YOUNG:  # the listed recent one still needs its own details
        good = _client(when).get_tournament_details
        bad = client.get_tournament_details
        client.get_tournament_details = lambda tid, **kw: (bad if tid == "b" else good)(tid, **kw)
    again = _run(tmp_path, client, "offline", at=NEXT)
    assert again.manifest.selection == first.manifest.selection
    assert again.diagnostics["unlisted_removed"] == []


@pytest.mark.parametrize("status,body", [(400, b'"Tournament not found."'), (404, b"")])
def test_tournament_gone_from_limitless_leaves_the_ranking(tmp_path, status, body):
    _run(tmp_path, _client(OLD), "one")
    client = _failing(_client(OLD, listed=("a",)), status, body)
    again = _run(tmp_path, client, "removed", at=NEXT)
    assert list(again.manifest.selection.tournament_ids) == ["a"]
    assert again.diagnostics["unlisted_removed"] == ["b"]
