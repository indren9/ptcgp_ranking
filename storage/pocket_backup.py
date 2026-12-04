"""Opt-in private Pocket RAW backup; no production wiring or cloud claims by default.

G1 candidate. Reuses TCG's immutable local object-store / ZIP and the
canonical Limitless validation and restore primitives, without changing TCG.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from sources.limitless.tournament_api.object_store import (
    DEFAULT_KEY_PREFIX,
    _run_manifest_key,
    _blob_key,
    _json_sha256,
    _safe_relative_path,
    _safe_key,
    _safe_run_id,
    persist_canonical_raw_run,
    restore_canonical_raw_run,
    validate_local_run_evidence,
)
from storage.tcg_private_raw import (
    PersistentLocalRawStore,
    RawArchive,
    _safe_path,
    backup_run,
)


class PocketRawIntegrityError(ValueError):
    """The original canonical run cannot be trusted; block downstream ranking."""


@dataclass(frozen=True)
class PocketBackupSettings:
    """All destinations explicit. Production launcher must opt in separately (G4)."""

    archive_root: Path
    staging_root: Path
    receipt_root: Path


BACKUP_EXIT_CODE = {
    "CLOUD_PENDING": 30,
    "CLOUD_ERROR": 31,
    "ARCHIVE_HOLD": 21,
    "ARCHIVE_ERROR": 22,
    "RAW_INTEGRITY_FAIL": 40,
    "REPLAY_MISMATCH": 41,
}


def _hex_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _disjoint(base: Path, other: Path) -> bool:
    a, b = base.resolve(), other.resolve()
    return a != b and not a.is_relative_to(b) and not b.is_relative_to(a)


def _require_roots(raw_root: Path, settings: PocketBackupSettings) -> None:
    roots = (raw_root, settings.archive_root, settings.staging_root, settings.receipt_root)
    for path in roots:
        _safe_path(path)
    if not raw_root.is_dir():
        raise ValueError("canonical RAW root not found")
    if not settings.archive_root.is_dir():
        # Never create the OneDrive destination on an unapproved run.
        raise FileNotFoundError("Pocket backup destination not provisioned (G4 HOLD)")
    if not settings.staging_root.is_dir():
        raise FileNotFoundError("staging root not provisioned")
    if not settings.receipt_root.is_dir():
        raise FileNotFoundError("receipt root not provisioned")
    if not all(_disjoint(a, b) for i, a in enumerate(roots) for b in roots[i + 1:]):
        raise ValueError("RAW, ZIP, temporary stage and receipts must use disjoint roots")
    if "onedrive" in str(settings.staging_root).casefold():
        raise ValueError("temporary RAW stage must be outside OneDrive")
    if "onedrive" in str(settings.receipt_root).casefold():
        raise ValueError("receipts must stay outside OneDrive")


def _receipt(
    settings: PocketBackupSettings,
    *,
    run_id: str,
    status: str,
    source_manifest_sha256: str | None,
    archive_sha256: str | None = None,
    archive_bytes: int | None = None,
    file_count: int | None = None,
    total_bytes: int | None = None,
    details: str | None = None,
    config_evidence: dict | None = None,
) -> dict[str, object]:
    record: dict[str, object] = {
        "schema_version": "pocket-backup-g1-v1",
        "run_id": run_id,
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "backup_exit_code": BACKUP_EXIT_CODE[status],
        "ranking_status": "NOT_EVALUATED_BY_BACKUP",
        "local_backup": "PASS" if status == "CLOUD_PENDING" else "NOT_VERIFIED",
        "cloud_backup": "PENDING" if status == "CLOUD_PENDING" else "NOT_VERIFIED",
        "source_manifest_sha256": source_manifest_sha256,
        "archive_name": run_id + ".zip",
        "archive_sha256": archive_sha256,
        "archive_bytes": archive_bytes,
        "file_count": file_count,
        "total_source_bytes": total_bytes,
        "recovery": "Retry archive only from this original run_id; no new API acquisition.",
        "details": details,
    }
    if config_evidence is not None:
        record["config_evidence"] = dict(config_evidence)
    # Receipts are independent immutable local evidence, never a new RAW copy.
    _safe_path(settings.receipt_root)
    if not settings.receipt_root.is_dir() or "onedrive" in str(settings.receipt_root).casefold():
        raise FileNotFoundError("approved non-OneDrive receipt root is not provisioned")
    destination = settings.receipt_root / run_id
    _safe_path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid4().hex + ".json"
    record["receipt_id"] = name
    with (destination / name).open("xb") as handle:
        raw = json.dumps(record, sort_keys=True, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    if (destination / name).read_bytes() != raw:
        raise OSError("backup receipt readback mismatch")
    record["receipt_path"] = str(destination / name)
    record["receipt_sha256"] = _hex_digest(raw)
    return record


def _json_object(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def _read_json_object(path, label):
    def unique_pairs(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f"{label} duplicate JSON key")
            value[key] = item
        return value

    def reject_constant(_):
        raise ValueError(f"{label} non-standard JSON number")

    return _json_object(json.loads(path.read_text(encoding="utf-8"),
                                   object_pairs_hook=unique_pairs, parse_constant=reject_constant), label)


def _typed_mapping(value, label, value_type):
    _json_object(value, label)
    if any(type(item) is not value_type for item in value.values()):
        raise ValueError(f"{label} invalid nested value")
    return value


def _object_array(value, label):
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f"{label} must be a JSON object array")
    return value


def _validate_ref_shapes(rows, label):
    if not isinstance(rows, list):
        raise ValueError(f"{label} must be a JSON array")
    for row in rows:
        _json_object(row, label + " entry")
        for key in ("payload_type", "snapshot_id", "sha256", "relative_path", "fetched_at"):
            if not isinstance(row.get(key), str) or not row[key]:
                raise ValueError(f"{label} invalid {key}")
        if row.get("tournament_id") is not None and not isinstance(row["tournament_id"], str):
            raise ValueError(f"{label} invalid tournament_id")
    return rows


def _validate_pocket_live(root: Path, run_id: str) -> dict:
    # Validate shapes before canonical code accesses nested objects. No broad
    # AttributeError catch that could conceal unrelated implementation bugs.
    run_id = _safe_run_id(run_id)
    run_root = root / "runs" / run_id
    original = _read_json_object(run_root / "manifest.json", "manifest")
    for key in ("scope", "software", "raw", "selection", "normalized", "aggregation", "contracts"):
        _json_object(original.get(key), "manifest." + key)
    _validate_ref_shapes(original["raw"].get("snapshot_refs"), "manifest.raw.snapshot_refs")
    ids = original["selection"].get("tournament_ids")
    if not isinstance(ids, list) or any(not isinstance(item, str) or not item for item in ids):
        raise ValueError("manifest.selection.tournament_ids invalid")
    if type(original["selection"].get("included_count")) is not int:
        raise ValueError("manifest.selection.included_count invalid")
    if not isinstance(original["software"].get("git_revision"), str) or not original["software"]["git_revision"]:
        raise ValueError("manifest.software.git_revision invalid")
    for key in ("policy_id", "game", "set_code", "set_name", "start", "end", "catalog_version"):
        if not isinstance(original["scope"].get(key), str) or not original["scope"][key]:
            raise ValueError("manifest.scope." + key + " invalid")
    if original["scope"].get("format") is not None and not isinstance(original["scope"]["format"], str):
        raise ValueError("manifest.scope.format invalid")
    for key in ("acquisition_started_at", "created_at"):
        if not isinstance(original.get(key), str) or not original[key]:
            raise ValueError("manifest." + key + " invalid")
    for key, kind in (("row_counts", int), ("hashes", str), ("diagnostics", int)):
        if key in original["normalized"]:
            _typed_mapping(original["normalized"][key], "manifest.normalized." + key, kind)
    if "pairing_exclusion_counts" in original["aggregation"]:
        _typed_mapping(original["aggregation"]["pairing_exclusion_counts"], "manifest.aggregation.pairing_exclusion_counts", int)
    if "deck_identity_diagnostics" in original["aggregation"]:
        _json_object(original["aggregation"]["deck_identity_diagnostics"], "manifest.aggregation.deck_identity_diagnostics")
    if "exclusion_counts" in original["selection"]:
        _typed_mapping(original["selection"]["exclusion_counts"], "manifest.selection.exclusion_counts", int)
    if "failures" in original["selection"] and not isinstance(original["selection"]["failures"], list):
        raise ValueError("manifest.selection.failures must be an array")
    _object_array(original.get("rate_limit_observations"), "manifest.rate_limit_observations")
    for key in ("top_meta_decklist", "matchup_raw", "dense_score"):
        contract = _json_object(original["contracts"].get(key), "manifest.contracts." + key)
        if (not isinstance(contract.get("columns"), list)
                or any(not isinstance(item, str) for item in contract["columns"])
                or type(contract.get("row_count")) is not int
                or not isinstance(contract.get("sha256"), str)):
            raise ValueError("manifest.contracts." + key + " invalid fields")
    manifest = validate_local_run_evidence(root, run_id)
    if original != manifest:
        raise ValueError("original manifest changed during validation")
    if not run_id.startswith("limitless-api-live-") or manifest.get("scope", {}).get("game") != "POCKET":
        raise ValueError("Pocket backup requires original Pocket LIVE evidence")
    raw_refs = _read_json_object(run_root / "raw_refs.json", "raw_refs")
    diagnostics = _read_json_object(run_root / "diagnostics.json", "diagnostics")
    _validate_ref_shapes(raw_refs.get("raw_refs"), "raw_refs.raw_refs")
    refs = manifest["raw"]["snapshot_refs"]
    ids = manifest["selection"]["tournament_ids"]
    def ordered(rows):
        return sorted(rows, key=lambda row: (row.get("tournament_id") or "", row["payload_type"], row["relative_path"]))
    if (raw_refs.get("run_id") != run_id or raw_refs.get("schema_version") != "1"
            or raw_refs.get("tournament_ids") != ids or ordered(raw_refs["raw_refs"]) != ordered(refs)):
        raise ValueError("Pocket run raw_refs disagrees with acquisition manifest")
    if (diagnostics.get("run_id") != run_id or diagnostics.get("execution_mode") != "live"
            or type(diagnostics.get("selected_tournament_count")) is not int
            or type(diagnostics.get("raw_ref_count")) is not int
            or diagnostics.get("selected_tournament_count") != len(ids)
            or diagnostics.get("raw_ref_count") != len(refs)
            or diagnostics.get("catalog_version") != manifest["scope"]["catalog_version"]):
        raise ValueError("Pocket original LIVE diagnostics disagree with manifest")
    # Diagnostic fields can vary by historical schema; validate known nested
    # shapes when present, without introducing a new scientific gate.
    for key in ("contract_hashes", "normalized_hashes"):
        if key in diagnostics:
            _typed_mapping(diagnostics[key], "diagnostics." + key, str)
    for key in ("contract_row_counts", "normalized_row_counts", "normalization_diagnostics",
                "pairing_diagnostics", "selection_exclusion_counts"):
        if key in diagnostics:
            _typed_mapping(diagnostics[key], "diagnostics." + key, int)
    if "selected_tournament_ids" in diagnostics and diagnostics["selected_tournament_ids"] != ids:
        raise ValueError("diagnostics.selected_tournament_ids disagrees with manifest")
    if "classification_by_tournament" in diagnostics:
        _object_array(diagnostics["classification_by_tournament"], "diagnostics.classification_by_tournament")
    if "selection_failures" in diagnostics and not isinstance(diagnostics["selection_failures"], list):
        raise ValueError("diagnostics.selection_failures must be an array")
    if "deck_identity_diagnostics" in diagnostics:
        identity = _json_object(diagnostics["deck_identity_diagnostics"], "diagnostics.deck_identity_diagnostics")
        for key in ("label_resolution", "duplicate_display_names"):
            if key in identity:
                _json_object(identity[key], "diagnostics.deck_identity_diagnostics." + key)
        for decks in (identity.get("duplicate_display_names") or {}).values():
            if not isinstance(decks, list) or any(not isinstance(item, str) for item in decks):
                raise ValueError("diagnostics duplicate_display_names invalid deck list")
    # Canonical validation already verifies every payload hash. Bind each
    # referenced metadata record to its immutable identity and payload hash.
    seen = set()
    metadata_by_path = {}
    for ref in refs:
        rel = _safe_relative_path(ref["relative_path"])
        if rel.as_posix().casefold() in seen or any(c in str(rel) for c in (chr(92), ":")):
            raise ValueError("duplicate or unsafe RAW reference")
        seen.add(rel.as_posix().casefold())
        parent = root / Path(rel.parent.as_posix())
        _safe_path(parent)
        metadata_path = parent / "metadata.json"
        if metadata_path not in metadata_by_path:
            metadata_by_path[metadata_path] = _read_json_object(metadata_path, "snapshot metadata")
        meta = metadata_by_path[metadata_path]
        sid, kind, digest = ref["snapshot_id"], ref["payload_type"], ref["sha256"]
        if meta.get("schema_version") != "1" or meta.get("snapshot_id") != sid:
            raise ValueError("RAW snapshot metadata identity mismatch")
        if kind.startswith("catalog:"):
            name = kind.split(":", 1)[1]
            if (ref.get("tournament_id") is not None or rel.as_posix() != f"catalog/{name}/snapshots/{sid}/catalog.json"
                    or meta.get("catalog_name") != name or meta.get("sha256") != digest or sid != digest):
                raise ValueError("RAW catalog metadata mismatch")
        else:
            tid = ref["tournament_id"]
            hashes = _json_object(meta.get("payload_hashes"), "metadata.payload_hashes")
            if set(hashes) != {"details", "standings", "pairings"} or any(not isinstance(v, str) for v in hashes.values()):
                raise ValueError("metadata.payload_hashes invalid")
            descriptor = {"schema_version": "1", "tournament_id": tid, "payload_hashes": hashes}
            if (kind not in {"details", "standings", "pairings"} or not tid
                    or rel.as_posix() != f"tournaments/{tid}/snapshots/{sid}/{kind}.json"
                    or meta.get("tournament_id") != tid or hashes.get(kind) != digest
                    or meta.get("bundle_sha256") != sid or _json_sha256(descriptor) != sid):
                raise ValueError("RAW tournament metadata mismatch")
    return manifest


def archive_pocket_run(
    raw_root: Path,
    run_id: str,
    settings: PocketBackupSettings,
    *,
    effective_capture: dict | None = None,
) -> dict[str, object]:
    """Fail closed on original RAW, but return independent ZIP/cloud failures.

    Validation happens before Core. A ZIP failure is reported separately and
    cannot turn valid scientific results into an acquisition failure.
    """
    raw_root = Path(raw_root)
    run_id = _safe_run_id(run_id)
    settings = PocketBackupSettings(*map(Path, (
        settings.archive_root, settings.staging_root, settings.receipt_root,
    )))
    source_path = raw_root / "runs" / run_id / "manifest.json"
    original_hash = None
    try:
        original_hash = _file_sha256(source_path)
        source_manifest = _validate_pocket_live(raw_root, run_id)
        if _file_sha256(source_path) != original_hash:
            raise ValueError("original manifest changed during validation")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Receipt failure must not mask the authoritative RAW integrity problem.
        try:
            _receipt(settings, run_id=run_id, status="RAW_INTEGRITY_FAIL",
                     source_manifest_sha256=original_hash,
                     details=f"{type(exc).__name__}: {exc}")
        except (OSError, ValueError):
            pass
        raise PocketRawIntegrityError(
            f"original Pocket RAW integrity failed for {run_id}"
        ) from exc

    from storage.pocket_provenance import (
        canonical_bytes, prepare_binding, publish_binding, sha,
    )
    binding = None
    config_evidence = None
    # A standalone archive-only retry can recover a previously captured
    # configuration; never infer or retrofit one for an historical RAW.
    if effective_capture is not None or (settings.receipt_root / run_id / "effective-config-v1.json").exists():
        config_evidence = {"status": "NOT_VERIFIED", "cloud_status": "NOT_VERIFIED",
                           "sidecar_status": "NOT_PACKAGED"}
        try:
            binding = prepare_binding(raw_root, settings, run_id, source_manifest, original_hash, effective_capture)
            if binding is None:
                raise ValueError("original configuration evidence unavailable")
            limitations = binding["effective_config"]["limitations"]
            config_evidence.update(
                status="INCOMPLETE" if limitations else "CAPTURED_PRE_CORE",
                limitations=limitations,
                effective_config_sha256=binding["effective_config_sha256"],
                capture_input_sha256=binding["capture_input_sha256"],
                local_binding_sha256=sha(canonical_bytes(binding)),
                local_binding="effective-config-v1.json",
                cloud_status="NOT_VERIFIED", sidecar_status="NOT_PACKAGED",
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            binding = None
            config_evidence.update(status="HOLD" if isinstance(exc, ValueError) else "ERROR",
                                   error_class=type(exc).__name__,
                                   error_reason=getattr(exc, "reason", type(exc).__name__))

    try:
        _require_roots(raw_root, settings)
        # One ephemeral staging pool, shared only during this backup attempt.
        with tempfile.TemporaryDirectory(
            prefix="pocket-backup-", dir=settings.staging_root
        ) as directory:
            store = PersistentLocalRawStore(Path(directory) / "objects")
            saved = persist_canonical_raw_run(
                raw_root, run_id, store, key_prefix=DEFAULT_KEY_PREFIX
            )
            preexisting = (settings.archive_root / (run_id + ".zip")).exists()
            try:
                archive = backup_run(store, settings.archive_root, run_id)
            except BadZipFile as exc:
                if preexisting:
                    raise ValueError("existing Pocket ZIP is incomplete or invalid; HOLD") from exc
                raise
            except OSError as exc:
                if preexisting and str(exc) == "RAW backup content mismatch":
                    raise ValueError("existing Pocket ZIP disagrees with original RAW; HOLD") from exc
                raise
            archive_sha = _file_sha256(archive.path)
            archive_size = archive.path.stat().st_size
            # Recheck source against mid-run modification, before leaving stage.
            try:
                _validate_pocket_live(raw_root, run_id)
                if _file_sha256(source_path) != original_hash:
                    raise ValueError("source manifest changed during backup")
            except (OSError, ValueError, KeyError, TypeError) as integrity_exc:
                raise PocketRawIntegrityError(
                    "original Pocket RAW changed during backup"
                ) from integrity_exc
            if binding is not None:
                try:
                    config_evidence.update(publish_binding(binding, archive.path, archive_sha))
                    config_evidence.update(sidecar_status="PASS", cloud_status="PENDING")
                except (OSError, ValueError) as exc:
                    config_evidence.update(status="HOLD" if isinstance(exc, ValueError) else "ERROR",
                                           error_class=type(exc).__name__,
                                           error_reason=getattr(exc, "reason", type(exc).__name__),
                                           cloud_status="NOT_VERIFIED", sidecar_status="ERROR")
            return _receipt(
                settings, run_id=run_id, status="CLOUD_PENDING",
                source_manifest_sha256=original_hash,
                archive_sha256=archive_sha, archive_bytes=archive_size,
                file_count=saved.file_count, total_bytes=saved.total_bytes,
                details="LOCAL_BACKUP PASS; OneDrive cloud readback not performed",
                config_evidence=config_evidence,
            )
    except PocketRawIntegrityError as exc:
        try:
            _receipt(settings, run_id=run_id, status="RAW_INTEGRITY_FAIL",
                     source_manifest_sha256=original_hash, details=str(exc))
        except (OSError, ValueError):
            pass
        raise
    except Exception as exc:
        # Source might have changed after the first validation. Verify again
        # before treating any persistence problem as an independent ZIP error.
        try:
            _validate_pocket_live(raw_root, run_id)
            if _file_sha256(source_path) != original_hash:
                raise ValueError("original RAW manifest changed during backup")
        except (OSError, ValueError, KeyError, TypeError) as integrity_exc:
            try:
                _receipt(settings, run_id=run_id, status="RAW_INTEGRITY_FAIL",
                         source_manifest_sha256=original_hash,
                         details=f"{type(integrity_exc).__name__}: {integrity_exc}")
            except (OSError, ValueError):
                pass
            raise PocketRawIntegrityError(
                f"original Pocket RAW integrity no longer valid for {run_id}"
            ) from integrity_exc
        # An existing ZIP collision, partial ZIP or missing destination stays HOLD.
        status = "ARCHIVE_HOLD" if isinstance(
            exc, (ValueError, FileExistsError, FileNotFoundError)
        ) else "ARCHIVE_ERROR"
        try:
            return _receipt(
                settings, run_id=run_id, status=status,
                source_manifest_sha256=original_hash,
                details=f"{type(exc).__name__}: {exc}",
                config_evidence=config_evidence,
            )
        except (OSError, ValueError) as receipt_exc:
            return {
                "run_id": run_id, "status": "ARCHIVE_ERROR",
                "backup_exit_code": BACKUP_EXIT_CODE["ARCHIVE_ERROR"],
                "details": f"ZIP error {type(exc).__name__}: {exc}; receipt error: {receipt_exc}",
                "source_manifest_sha256": original_hash,
                "receipt_path": None,
                "config_evidence": config_evidence,
                "ranking_status": "NOT_EVALUATED_BY_BACKUP",
            }


def _verified_archive_backend(
    archive_path: Path, run_id: str, expected_archive_sha256: str
) -> RawArchive:
    """Require independent ZIP hash and validate every immutable index entry."""
    _safe_path(archive_path)
    if _file_sha256(archive_path) != expected_archive_sha256:
        raise ValueError("REPLAY_MISMATCH: ZIP SHA-256 disagrees with receipt")
    key = _run_manifest_key(DEFAULT_KEY_PREFIX, run_id)
    with ZipFile(archive_path, "r") as zip_file:
        names = zip_file.namelist()
        if len(set(names)) != len(names) or key not in names:
            raise ValueError("REPLAY_MISMATCH: ZIP duplicate entries/missing index")
        index_bytes = zip_file.read(key)
        index = json.loads(index_bytes)
        if str(index.get("run_id")) != run_id or str(index.get("schema_version")) != "1":
            raise ValueError("REPLAY_MISMATCH: original identity/index schema")
        expected = {key}
        paths = set()
        objects = {}
        for row in index["files"]:
            relative = _safe_relative_path(row["relative_path"]).as_posix()
            if relative.casefold() in paths or relative != row["relative_path"] or any(c in relative for c in (chr(92), ":")):
                raise ValueError("REPLAY_MISMATCH: duplicate or unsafe relative path")
            paths.add(relative.casefold())
            object_key = _safe_key(row["object_key"])
            digest, size = row["sha256"], int(row["size"])
            if object_key != _blob_key(DEFAULT_KEY_PREFIX, digest) or object_key == key:
                raise ValueError("REPLAY_MISMATCH: invalid content-addressed key")
            if object_key in objects:
                if objects[object_key] != (digest, size):
                    raise ValueError("REPLAY_MISMATCH: conflicting shared object")
                continue
            objects[object_key] = (digest, size)
            expected.add(object_key)
            data = zip_file.read(object_key)
            if _hex_digest(data) != digest or len(data) != size:
                raise ValueError("REPLAY_MISMATCH: archived object hash/size")
        original = next((row for row in index["files"] if row["relative_path"] == f"runs/{run_id}/manifest.json"), None)
        if original is None:
            raise ValueError("REPLAY_MISMATCH: missing original acquisition manifest")
        source = json.loads(zip_file.read(original["object_key"]))
        if source.get("scope", {}).get("game") != "POCKET" or source.get("run_id") != run_id or not run_id.startswith("limitless-api-live-"):
            raise ValueError("REPLAY_MISMATCH: not original Pocket LIVE evidence")
        if _hex_digest(zip_file.read(original["object_key"])) != index.get("source_manifest_sha256"):
            raise ValueError("REPLAY_MISMATCH: original manifest hash")
        required = {f"runs/{run_id}/{name}" for name in ("manifest.json", "raw_refs.json", "diagnostics.json")}
        for ref in source["raw"]["snapshot_refs"]:
            relative = _safe_relative_path(ref["relative_path"])
            required.add(relative.as_posix())
            required.add((relative.parent / "metadata.json").as_posix())
        if {row["relative_path"] for row in index["files"]} != required:
            raise ValueError("REPLAY_MISMATCH: missing or unexpected RAW paths")
        if set(names) != expected or zip_file.testzip() is not None:
            raise ValueError("REPLAY_MISMATCH: ZIP inventory/CRC")
    return RawArchive(archive_path)


def restore_pocket_run_isolated(
    archive_path: Path,
    *,
    run_id: str,
    expected_archive_sha256: str,
    destination_root: Path,
) -> dict[str, object]:
    """Explicit offline-only restore into an entirely new isolated destination."""
    run_id = _safe_run_id(run_id)
    destination_root = Path(destination_root)
    _safe_path(destination_root)
    if destination_root.exists():
        raise ValueError("restore destination must not already exist")
    if "onedrive" in str(destination_root).casefold():
        raise ValueError("restore destination may not be inside OneDrive")
    if not destination_root.parent.is_dir():
        raise FileNotFoundError("isolated restore parent absent")
    backend = _verified_archive_backend(Path(archive_path), run_id, expected_archive_sha256)
    saved = restore_canonical_raw_run(
        destination_root, run_id, backend,
        key_prefix=DEFAULT_KEY_PREFIX, restore_latest_pointers=False,
    )
    manifest = _validate_pocket_live(destination_root, run_id)
    return {
        "status": "OFFLINE_REPLAY_SOURCE_PASS",
        "run_id": run_id,
        "source_manifest_sha256": saved.source_manifest_sha256,
        "file_count": saved.file_count,
        "scope": manifest["scope"],
        "acquisition_started_at": manifest["acquisition_started_at"],
        "source_revision": (manifest.get("software") or {}).get("git_revision"),
        "full_ranking_reproducibility": "HOLD_UNTIL_EXACT_PROFILE_CATALOG_REVISION",
    }


def historical_replay_gate(
    raw_root: Path,
    run_id: str,
    *,
    source_revision: str | None,
    effective_profile_sha256: str | None,
    historical_catalog_version: str | None,
) -> dict[str, object]:
    """Determine readiness; never silently resolve today's Pocket scope/catalog."""
    manifest = _validate_pocket_live(raw_root, _safe_run_id(run_id))
    scope = manifest["scope"]
    frozen_revision = (manifest.get("software") or {}).get("git_revision")
    matching_revision = bool(frozen_revision and source_revision
                             and frozen_revision == source_revision)
    # The canonical acquisition manifest does not bind an effective ranking
    # profile. A supplied hash alone cannot establish that historical fact.
    has_exact_config = False
    matching_catalog = bool(historical_catalog_version
                            and historical_catalog_version == scope["catalog_version"])
    return {
        "run_id": run_id,
        "scope": scope,
        "acquisition_started_at": manifest["acquisition_started_at"],
        "selection_ids": manifest["selection"]["tournament_ids"],
        "eligibility": manifest.get("eligibility"),
        "source_revision": frozen_revision,
        "status": "ACQUISITION_REPLAY_ONLY_FULL_RANKING_HOLD",
        "required": {
            "matching_source_revision": matching_revision,
            "original_effective_profile_identified": has_exact_config,
            "matching_historical_catalog_version": matching_catalog,
        },
        "warning": "Effective ranking profile is not bound by acquisition manifest; independent provenance required",
    }


def frozen_pocket_acquisition_replay_kwargs(
    raw_root: Path, original_run_id: str
) -> dict[str, object]:
    """Prepare exact offline acquisition inputs from original evidence only.

    Callers in G2 must use an isolated restored root and original source code;
    this function performs no replay, network call or directory write.
    """
    from acquisition.scope import EligibilityPolicy, ScopePolicy
    from sources.limitless.tournament_api.release_catalog import parse_utc_datetime

    original_run_id = _safe_run_id(original_run_id)
    manifest = _validate_pocket_live(raw_root, original_run_id)
    item = manifest["scope"]
    if str(item["game"]).upper() != "POCKET":
        raise ValueError("frozen Pocket replay requires POCKET source manifest")
    scope = ScopePolicy(
        policy_id=item["policy_id"],
        game=item["game"],
        format=item.get("format"),
        set_code=item["set_code"],
        set_name=item["set_name"],
        start_datetime=parse_utc_datetime(item["start"], field_name="scope.start"),
        end_datetime=parse_utc_datetime(item["end"], field_name="scope.end"),
        catalog_version=item["catalog_version"],
    )
    schema = str(manifest["schema_version"])
    if schema == "1":
        eligibility = EligibilityPolicy()
    elif schema == "2":
        original = manifest["eligibility"]
        eligibility = EligibilityPolicy(
            policy_id=original["policy_id"],
            game=original["game"],
            allowed_formats=tuple(original["allowed_formats"]),
            require_public=original["require_public"],
            require_decklists=original["require_decklists"],
            require_online=original["require_online"],
            allowed_platforms=(
                tuple(original["allowed_platforms"])
                if original.get("allowed_platforms") is not None else None
            ),
        )
    else:
        raise ValueError("unsupported historical eligibility schema")

    return {
        "game": "POCKET",
        "format": scope.format,
        "set_mode": "code",
        "set_code": scope.set_code,
        "resolved_scope": scope,
        "acquisition_started_at": parse_utc_datetime(
            manifest["acquisition_started_at"], field_name="acquisition_started_at"
        ),
        "execution_mode": "offline",
        "raw_store_root": Path(raw_root),
        "replay_run_id": original_run_id,
        "eligibility": eligibility,
    }


def classify_cloud_readback(
    local_receipt: dict[str, object], *,
    authenticated: bool,
    remote_size: int | None = None,
    local_quickxor: str | None = None,
    remote_quickxor: str | None = None,
    downloaded_sha256: str | None = None,
    readback_error: bool = False,
) -> dict[str, object]:
    """Pure evidence classification for G4 design; no network or publication.

    The caller must independently obtain remote metadata/content using
    authorized readback. Matching metadata alone never proves content SHA.
    This does not update an immutable archive receipt.
    """
    if local_receipt.get("local_backup") != "PASS":
        raise ValueError("verified local archive receipt required")
    result = {"local_backup": "PASS", "cloud_backup": "PENDING",
              "status": "CLOUD_PENDING", "backup_exit_code": 30,
              "metadata_verification": "NOT_VERIFIED",
              "downloaded_content_verification": "NOT_VERIFIED",
              "ranking_status": "NOT_EVALUATED_BY_BACKUP"}
    if local_receipt.get("config_evidence") is not None:
        result["config_cloud_status"] = "NOT_VERIFIED"
        result["package_cloud_status"] = "NOT_VERIFIED"
        result["verification_scope"] = "RAW_ZIP_ONLY"
    if not authenticated:
        return result
    def error():
        result.update(status="CLOUD_ERROR", cloud_backup="ERROR", backup_exit_code=31)
        return result
    if readback_error:
        return error()
    if remote_size is not None and remote_size != local_receipt["archive_bytes"]:
        result["metadata_verification"] = "FAIL"
        return error()
    if local_quickxor and remote_quickxor and local_quickxor != remote_quickxor:
        result["metadata_verification"] = "FAIL"
        return error()
    if remote_size is not None and local_quickxor and remote_quickxor:
        result["metadata_verification"] = "PASS"
    if downloaded_sha256 is not None:
        if downloaded_sha256 != local_receipt["archive_sha256"]:
            result["downloaded_content_verification"] = "FAIL"
            return error()
        result["downloaded_content_verification"] = "PASS"
        if result["metadata_verification"] == "PASS":
            result.update(status="CLOUD_PASS", cloud_backup="PASS", backup_exit_code=0)
    return result
