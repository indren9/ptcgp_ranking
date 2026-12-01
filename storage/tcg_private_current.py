"""Private CURRENT generations. COMPLETED index is never touched.

Reader contract: pointer -> immutable manifest -> verified files. A failed
writer may leave an orphan generation; it cannot change the prior pointer.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from scripts.latest_completed_meta import validate_bundle
from storage.tcg_private_set_layout import FILES, _fsync_copy, _set_dir_name
from storage.tcg_private_raw import _safe_path
from sources.limitless.tournament_api.release_catalog import parse_utc_datetime

RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _json(path):
    _safe_path(path)
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, payload):
    _safe_path(path)
    with path.open("x", encoding="utf-8", newline="\n") as out:
        json.dump(payload, out, sort_keys=True, indent=2, ensure_ascii=False)
        out.write("\n")
        out.flush()
        os.fsync(out.fileno())


def _utc(value):
    return parse_utc_datetime(value, field_name="current boundary")


def _generation(root, window, run_id):
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("unsafe CURRENT run id")
    return root / "current" / "standard" / _set_dir_name(window) / "runs" / run_id


def _verify_evidence(manifest, evidence, run_id):
    """Cross-check the production reconciliation receipt before visibility."""
    source = manifest.get("source") or {}
    api = source.get("tournament_api") or {}
    raw_input = (manifest.get("inputs") or {}).get("acquisition_manifest") or {}
    config = manifest.get("configuration") or {}
    if (source.get("acquisition") != "Tournament API"
            or api.get("run_id") != run_id or raw_input.get("run_id") != run_id
            or raw_input.get("sha256") != evidence.get("raw_manifest_sha256")
            or config.get("profile_sha256") != evidence.get("effective_yaml_sha256")
            or config.get("source_revision") != evidence.get("source_revision")
            or evidence.get("replay_network_calls") != 0
            or evidence.get("mars_rows") != manifest["outputs"]["ranking"].get("rows")
            or not evidence.get("mars_rows")):
        raise ValueError("CURRENT acquisition/replay evidence mismatch")
    for key in ("raw_manifest_sha256","effective_yaml_sha256","backup_sha256","replay_manifest_sha256"):
        if not re.fullmatch(r"[0-9a-f]{64}", str(evidence.get(key) or "")):
            raise ValueError("CURRENT evidence hash missing or invalid: " + key)
    if not RUN_ID.fullmatch(str(evidence.get("replay_run_id") or "")):
        raise ValueError("CURRENT replay identity missing")


def _verify_generation(root, pointer):
    if pointer.get("schema_version") != 1:
        raise ValueError("unknown CURRENT pointer schema")
    window = pointer["window"]
    path = _generation(root, window, pointer["run_id"])
    _safe_path(path)
    manifest_path = path / FILES["manifest"]
    _safe_path(manifest_path)
    if sha(manifest_path) != pointer["manifest_sha256"]:
        raise ValueError("CURRENT manifest hash mismatch")
    manifest = _json(manifest_path)
    if (manifest.get("artifact") != "tcg-private-current"
            or manifest.get("game") != "PTCG"
            or manifest.get("format") != "standard"
            or manifest.get("window") != window
            or manifest.get("raw_run_id") != pointer["run_id"]
            or not _utc(window["start"]) < _utc(window["end"])):
        raise ValueError("CURRENT manifest identity mismatch")
    _verify_evidence(manifest, manifest["evidence"], pointer["run_id"])
    for kind in ("ranking", "heatmap"):
        file = path / FILES[kind]
        _safe_path(file)
        if (manifest["outputs"][kind]["path"] != FILES[kind]
                or sha(file) != manifest["outputs"][kind]["sha256"]):
            raise ValueError("CURRENT artifact hash mismatch")
    return path, manifest


def latest_current(root):
    root = Path(root).absolute()
    pointer_path = root / "current" / "standard" / "latest.json"
    _safe_path(pointer_path)
    if not pointer_path.exists():
        return None
    return _verify_generation(root, _json(pointer_path))


def publish_current(*, root, bundle_dir, window, run_id, evidence, failure_injector=None):
    """Called under the daily writer lock, after RAW backup and exact replay."""
    root, bundle_dir = Path(root).absolute(), Path(bundle_dir)
    if window["code"].startswith("TMP-"):
        raise ValueError("TEMP is not a canonical private publication")
    if not _utc(window["start"]) < _utc(window["end"]):
        raise ValueError("invalid CURRENT window")
    verified = validate_bundle(bundle_dir, {"action": "publish", "completed_set": window}, allow_current=True)
    if (verified.get("artifact") != "tcg-private-current"
            or verified.get("game") != "PTCG" or verified.get("format") != "standard"
            or verified["set"] != {"code": window["code"], "name": window["name"]}
            or verified["snapshot"]["collection_window"] != {k: window[k] for k in ("start", "end")}
            or verified["source"]["tournament_api"]["catalog_version"] != window["catalog_version"]
            or verified["source"]["tournament_api"]["run_id"] != run_id):
        raise ValueError("CURRENT bundle scope mismatch")
    _verify_evidence(verified, evidence, run_id)
    previous = latest_current(root)
    if previous:
        old = previous[1]["window"]
        if _utc(window["end"]) <= _utc(old["end"]):
            raise ValueError("CURRENT time would regress or repeat")
        if _utc(window["start"]) < _utc(old["start"]):
            raise ValueError("CURRENT start would regress")
        if old["code"] == window["code"] and any(old[k] != window[k] for k in ("name", "start", "catalog_version")):
            raise ValueError("CURRENT same-code lineage changed")
        if old["code"] != window["code"] and _utc(window["start"]) < _utc(old["end"]):
            raise ValueError("CURRENT rollover overlaps previous observation")
    target = _generation(root, window, run_id)
    _safe_path(target)
    target.mkdir(parents=True, exist_ok=False)
    for kind, filename in (("ranking", "ranking.csv"), ("heatmap", "heatmap.png")):
        dest = target / FILES[kind]
        _fsync_copy(bundle_dir / filename, dest)
        if sha(dest) != verified["outputs"][kind]["sha256"]:
            raise ValueError("CURRENT staged bytes differ")
        verified["outputs"][kind]["path"] = FILES[kind]
    manifest_path = target / FILES["manifest"]
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest = {**verified, "window": window, "raw_run_id": run_id, "evidence": evidence}
    _write(manifest_path, manifest)
    pointer = {"schema_version": 1, "window": window, "run_id": run_id,
               "manifest_sha256": sha(manifest_path)}
    _verify_generation(root, pointer)
    if failure_injector:
        failure_injector("before_pointer")
    pointer_path = root / "current" / "standard" / "latest.json"
    _safe_path(pointer_path)
    fd, name = tempfile.mkstemp(prefix=".current-", suffix=".tmp", dir=pointer_path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
            json.dump(pointer, out, sort_keys=True, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, pointer_path)
    finally:
        temp.unlink(missing_ok=True)
    return _verify_generation(root, _json(pointer_path))
