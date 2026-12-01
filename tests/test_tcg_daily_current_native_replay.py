"""Native offline scope regression; no network or production paths."""
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from pipelines.deck_ranking import (
    _api_resolved_scope_from_config, _tcg_offline_scope_time,
)
from sources.limitless.tournament_api import object_store

NOW = datetime(2026, 12, 1, 10, tzinfo=UTC)
SOURCE = datetime(2026, 11, 26, 13, 55, 45, 932894, tzinfo=UTC)


def cfg():
    result = yaml.safe_load(Path("config/tcg.yaml").read_text(encoding="utf-8"))
    api = result["source"]["tournament_api"]
    api.update(execution_mode="offline", replay_run_id="verified-run",
               window={"mode": "code", "code": "DLR"})
    return result


def evidence(game="PTCG", code="DLR", fmt="STANDARD"):
    return {"scope": {"game": game, "set_code": code, "format": fmt},
            "acquisition_started_at": SOURCE.isoformat()}


def test_current_replay_pins_source_scope(monkeypatch):
    monkeypatch.setattr(object_store, "validate_local_run_evidence",
                        lambda root, run_id: evidence())
    profile = cfg()
    pinned = _tcg_offline_scope_time(base=Path.cwd(), cfg=profile, started=NOW)
    assert pinned == SOURCE
    scope = _api_resolved_scope_from_config(
        base=Path.cwd(), cfg=profile, acquisition_started_at=pinned)
    assert scope.set_code == "DLR"
    assert scope.end_datetime == SOURCE


@pytest.mark.parametrize("manifest", [
    evidence(game="POCKET"), evidence(code="30C"), evidence(fmt="EXPANDED"),
])
def test_mismatched_identity_fails_closed(monkeypatch, manifest):
    monkeypatch.setattr(object_store, "validate_local_run_evidence",
                        lambda root, run_id: manifest)
    with pytest.raises(ValueError):
        _tcg_offline_scope_time(base=Path.cwd(), cfg=cfg(), started=NOW)


def test_invalid_evidence_fails_closed(monkeypatch):
    def invalid(root, run_id):
        raise ValueError("invalid source evidence")
    monkeypatch.setattr(object_store, "validate_local_run_evidence", invalid)
    with pytest.raises(ValueError, match="invalid source evidence"):
        _tcg_offline_scope_time(base=Path.cwd(), cfg=cfg(), started=NOW)


@pytest.mark.parametrize("game, mode, window", [
    ("POCKET", "offline", {"mode": "code", "code": "DLR"}),
    ("PTCG", "live", {"mode": "code", "code": "DLR"}),
    ("PTCG", "offline", {"mode": "latest_completed"}),
])
def test_other_paths_unchanged(monkeypatch, game, mode, window):
    def unexpected(*args):
        pytest.fail("unrelated path must not load replay evidence")
    monkeypatch.setattr(object_store, "validate_local_run_evidence", unexpected)
    profile = cfg()
    profile["source"]["game"] = game
    profile["source"]["tournament_api"].update(execution_mode=mode, window=window)
    assert _tcg_offline_scope_time(base=Path.cwd(), cfg=profile, started=NOW) == NOW
