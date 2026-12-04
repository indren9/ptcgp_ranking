"""Pocket-only recoverable configuration evidence; no cloud I/O or science changes."""
from dataclasses import asdict
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
import math
import os
from pathlib import Path
import platform
import re
import subprocess

from acquisition.scope import EligibilityPolicy
from mars.config import MARSConfig
from storage.tcg_private_raw import _safe_path



class ConfigEvidenceError(ValueError):
    """Fixed non-secret error identity for independent config packaging."""
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def canonical_bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True,
                          capture_output=True, timeout=15).stdout


def _reference(path, code_root, revision):
    """Only verified Git references are recoverable; never copy arbitrary files."""
    try:
        path = Path(path).resolve()
        data = path.read_bytes()
        digest = sha(data)
    except OSError:
        return {"status": "UNAVAILABLE"}
    try:
        relative = path.relative_to(code_root.resolve()).as_posix()
        if not revision or not re.fullmatch(r"[0-9a-f]{40,64}", revision):
            raise ValueError("unverified revision")
        blob = _git(code_root, "show", f"{revision}:{relative}")
        if blob == data:
            transform = "IDENTITY"
        elif b"\r" not in blob and blob.replace(b"\n", b"\r\n") == data:
            # Git autocrlf on Windows changes catalog/alias file bytes.
            # Record the exact reversible transform, never just a semantic hash.
            transform = "LF_TO_CRLF"
        else:
            raise ValueError("different bytes")
        ref = {"status": "VERIFIED_GIT", "revision": revision, "repo_path": relative,
               "sha256": digest, "git_blob_sha256": sha(blob), "checkout_transform": transform}
        recover_reference(ref, blob)
        return ref
    except (ValueError, OSError, subprocess.SubprocessError):
        return {"status": "UNBOUND_CONTENT", "sha256": digest}



def recover_reference(reference, git_blob):
    """Reconstruct the exact local bytes from the verified revision's blob."""
    if reference.get("status") != "VERIFIED_GIT" or sha(git_blob) != reference.get("git_blob_sha256"):
        raise ValueError("configuration reference Git blob mismatch")
    transform = reference.get("checkout_transform")
    if transform == "IDENTITY":
        data = git_blob
    elif transform == "LF_TO_CRLF" and b"\r" not in git_blob:
        data = git_blob.replace(b"\n", b"\r\n")
    else:
        raise ValueError("invalid configuration reference transform")
    if sha(data) != reference.get("sha256"):
        raise ValueError("configuration reference checkout hash mismatch")
    return data


# Capture only the explicitly used scientific settings, not arbitrary YAML keys,
# environment variables, credentials, operational endpoints or absolute paths.
_FIELDS = {
    "top_meta": {"threshold_pct": None, "ensure_at_least": None},
    "analysis": {"candidate_pool": {"share_pct": None}, "wildcard_pass": {
        "enabled": None, "min_coverage_vs_core_pct": None, "min_n_vs_core": None}},
    "wr_policy": {"tie_handling": None, "mirror_diagonal": None},
    "nan_filter": {"mode": None, "max_nan_ratio": None, "min_nan_allowed": None,
        "use_ceil": None, "dynamic": {"min_nan_ratio": None, "max_nan_ratio": None,
            "step": None, "target_share_pct": None, "min_axis_count": None}},
    "saving": {"output_profile": None, "include_time_when_changed": None,
        "filename_prefix_with_set": None, "duplicate_legacy_latest": None},
}


def _select(value, schema, limitations):
    if not isinstance(value, dict):
        raise ValueError("scientific config section must be an object")
    if set(value) - set(schema):
        limitations.add("UNRECOGNIZED_SCIENTIFIC_SETTING")
    selected = {}
    for key, nested in schema.items():
        if key not in value:
            continue
        item = value[key]
        if nested is not None:
            selected[key] = _select(item or {}, nested, limitations)
        elif item is None or type(item) in (bool, int, float):
            selected[key] = item
        elif isinstance(item, str):
            # Preserve supported textual config values, never arbitrary strings
            # (e.g. accidentally pasted credentials in a numeric setting).
            enums = {"mode": {"fixed", "dynamic"}, "tie_handling": {"exclude", "half"},
                     "output_profile": {"user", "reproducible", "debug"}}
            normalized = item.strip().lower()
            if key in enums:
                if normalized not in enums[key]:
                    raise ValueError("unsupported scientific enum")
            elif normalized not in {"", "none", "null", "true", "false"}:
                if not math.isfinite(float(item)):
                    raise ValueError("nonfinite scientific setting")
            selected[key] = item
        else:
            raise ValueError("scientific scalar expected")
    return selected


def capture_effective_config(cfg, *, base, catalog_path, stages):
    """Observe the resolved in-memory profile, before acquisition/Core.

    Defaults in code are tied to the verified revision. Explicitly expand
    MARSConfig and effective stage switches; actual acquisition scope and
    eligibility are subsequently bound from the validated original manifest.
    """
    limitations = set()
    try:
        base = Path(base)
        code_root = Path(__file__).resolve().parents[1]
        revision = None
        try:
            revision = _git(code_root, "rev-parse", "HEAD").decode("ascii").strip()
            if _git(code_root, "status", "--porcelain", "--untracked-files=normal"):
                limitations.add("SOURCE_TREE_DIRTY")
        except (OSError, UnicodeError, subprocess.SubprocessError):
            limitations.add("SOURCE_REVISION_UNAVAILABLE")
        profile = {key: _select(cfg.get(key) or {}, schema, limitations)
                   for key, schema in _FIELDS.items()}
        mars = asdict(MARSConfig(**(cfg.get("mars") or {})))
        for key, value in mars.items():
            if key == "META_GAP_POLICY":
                if value not in ("encounter", "uniform", "proportional"):
                    raise ValueError("invalid MARS meta gap policy")
            elif isinstance(value, (tuple, list)):
                if any(type(x) not in (int, float) for x in value):
                    raise ValueError("non-numeric MARS sequence")
            elif value is not None and type(value) not in (int, float, bool):
                raise ValueError("non-numeric MARS parameter")
        profile["mars"] = mars
        api = ((cfg.get("source") or {}).get("tournament_api") or {})
        profile["acquisition"] = {
            "execution_mode": str(api.get("execution_mode") or "live").strip().lower(),
            "cache_ttl_min": float(api.get("cache_ttl_min", 0)),
            "min_request_interval_seconds": float(api.get("min_request_interval_seconds", 0)),
            "discovery_page_size": int(api.get("discovery_page_size", 50)),
            "discovery_max_pages": int(api.get("discovery_max_pages", 20)),
            "reuse_latest_raw": bool(api.get("reuse_latest_raw", True)),
        }
        profile["stages"] = dict(stages)
        if ((stages.get("run_mars") or stages.get("run_report") or stages.get("run_heatmap"))
                and not stages.get("run_core")) or ((stages.get("run_report") or stages.get("run_heatmap"))
                and not stages.get("run_mars")):
            limitations.add("PRIOR_STAGE_ARTIFACTS_NOT_BOUND")
        profile["canonical_core_alias_override"] = {}
        alias = cfg.get("alias") or {}
        profile["report_alias_apply"] = bool(alias.get("apply", True))
        qr = cfg.get("qr_decklists") or {}
        profile["qr_enabled"] = bool(qr.get("enabled", False))
        refs = {"release_catalog": _reference(catalog_path, code_root, revision)}
        if stages.get("run_report") and profile["report_alias_apply"]:
            refs["report_alias_map"] = _reference(base / alias.get("file", "config/alias_map.json"), code_root, revision)
        if stages.get("run_mars") and profile["qr_enabled"]:
            from pipelines.pocket_qr import DB_SHA, DB_COMMIT, POLICY, PROTOTYPE_SHA
            refs["qr_database"] = _reference(base / (qr.get("database") or "data/reference/pocket_qr_cards.json"), code_root, revision)
            profile["qr_identity"] = {"expected_sha256": DB_SHA, "database_commit": DB_COMMIT,
                                      "policy": POLICY, "prototype_sha256": PROTOTYPE_SHA}
            if refs["qr_database"].get("sha256") != DB_SHA:
                limitations.add("QR_DATABASE_EXPECTED_HASH_MISMATCH")
        for role, ref in refs.items():
            if ref["status"] != "VERIFIED_GIT":
                limitations.add("UNBOUND_REFERENCE_" + role.upper())
        packages = ["numpy", "pandas", "scipy", "PyYAML", "requests"]
        if stages.get("run_report"):
            packages.append("openpyxl")
        if stages.get("run_heatmap"):
            packages += ["matplotlib", "seaborn"]
        if stages.get("run_mars") and profile["qr_enabled"]:
            packages += ["qrcode", "opencv-python-headless", "Pillow"]
        dependencies = {}
        for package in sorted(set(packages)):
            try:
                dependencies[package] = version(package)
            except PackageNotFoundError:
                limitations.add("DEPENDENCY_VERSION_UNAVAILABLE")
                dependencies[package] = None
        result = {"observed_revision": revision, "profile": profile, "references": refs,
                  "python": platform.python_version(), "dependencies": dependencies,
                  "limitations": sorted(limitations)}
        # Round-trip normalizes tuples and ensures no unsupported values.
        return json.loads(canonical_bytes(result))
    except (ValueError, TypeError, KeyError, OSError, ImportError) as exc:
        # Configuration evidence failures must not block valid ranking.
        # Do not echo arbitrary configuration or exception text into evidence.
        return {"limitations": ["CONFIG_CAPTURE_" + type(exc).__name__]}


def bind_capture(capture, manifest, source_sha):
    effective = dict(capture)
    limitations = set(effective.get("limitations", []))
    profile = effective.get("profile")
    # A revision/hash supplied without the actual resolved profile is never
    # sufficient, including on an explicitly requested archive-only retry.
    required = {"mars", "effective_core", "stages", "effective_output_profile", "acquisition"}
    if (not isinstance(profile, dict) or not required.issubset(profile)
            or not isinstance(profile.get("mars"), dict)
            or set(profile["mars"]) != set(asdict(MARSConfig()))
            or not isinstance(effective.get("references"), dict)
            or not isinstance(effective.get("dependencies"), dict)
            or not isinstance(effective.get("python"), str)):
        limitations.add("CONFIG_CAPTURE_INCOMPLETE")
    revision = manifest["software"]["git_revision"]
    if effective.get("observed_revision") != revision:
        limitations.add("SOURCE_REVISION_MISMATCH")
    effective["limitations"] = sorted(limitations)
    effective["source_revision"] = revision
    effective["source"] = manifest["source"]
    if not re.fullmatch(r"[0-9a-f]{40,64}", revision):
        limitations.add("SOURCE_REVISION_NOT_EXACT")
    effective["limitations"] = sorted(limitations)
    effective["scope"] = manifest["scope"]
    effective["eligibility"] = manifest.get("eligibility") or asdict(EligibilityPolicy())
    effective["acquisition_started_at"] = manifest["acquisition_started_at"]
    return {"schema": "pocket-effective-config-v1", "run_id": manifest["run_id"],
            "source_manifest_sha256": source_sha,
            "capture_input_sha256": sha(canonical_bytes(capture)),
            "effective_config_sha256": sha(canonical_bytes(effective)),
            "effective_config": effective}


def immutable_write(path, data):
    _safe_path(path)
    try:
        with path.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError:
        pass
    if path.read_bytes() != data:
        raise ConfigEvidenceError("IMMUTABLE_CONFIG_CONFLICT", "immutable configuration evidence conflict")
    return sha(data)


def validate_binding(binding, run_id, source_sha):
    if (not isinstance(binding, dict) or binding.get("schema") != "pocket-effective-config-v1"
            or binding.get("run_id") != run_id or binding.get("source_manifest_sha256") != source_sha
            or not isinstance(binding.get("effective_config"), dict)
            or not isinstance(binding["effective_config"].get("limitations"), list)
            or any(not isinstance(item, str) for item in binding["effective_config"]["limitations"])
            or not isinstance(binding.get("capture_input_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", binding["capture_input_sha256"])
            or binding.get("effective_config_sha256") != sha(canonical_bytes(binding["effective_config"]))):
        raise ConfigEvidenceError("BINDING_IDENTITY_MISMATCH", "configuration evidence identity/hash mismatch")
    return binding


def prepare_binding(raw_root, settings, run_id, manifest, source_sha, capture):
    """Persist original capture before archive I/O; no historical retrofit."""
    from storage.pocket_backup import _disjoint
    root = settings.receipt_root
    _safe_path(root)
    if (not root.is_dir() or "onedrive" in str(root).casefold()
            or not all(_disjoint(root, p) for p in (raw_root, settings.archive_root, settings.staging_root))):
        raise ConfigEvidenceError("CONFIG_RECEIPT_ROOT_INVALID", "configuration receipt root invalid")
    local = root / run_id / "effective-config-v1.json"
    _safe_path(local)
    if not local.exists() and capture is None:
        return None
    if not local.exists() and (settings.archive_root / (run_id + ".zip")).exists():
        raise ConfigEvidenceError("HISTORICAL_RETROFIT_REFUSED", "refusing to retrofit configuration to existing archive")
    if capture is not None:
        binding = bind_capture(capture, manifest, source_sha)
        local.parent.mkdir(exist_ok=True)
        immutable_write(local, canonical_bytes(binding))
    else:
        binding = json.loads(local.read_bytes())
    validate_binding(binding, run_id, source_sha)
    effective = binding["effective_config"]
    if (effective.get("source_revision") != manifest["software"]["git_revision"]
            or effective.get("scope") != manifest["scope"]
            or effective.get("acquisition_started_at") != manifest["acquisition_started_at"]):
        raise ConfigEvidenceError("BINDING_MANIFEST_MISMATCH", "configuration binding differs from original manifest")
    if local.read_bytes() != canonical_bytes(binding):
        raise ConfigEvidenceError("BINDING_BYTES_NOT_CANONICAL", "configuration binding bytes are not canonical")
    return binding


def publish_binding(binding, archive, archive_sha):
    """The sibling file binds configuration content to exact immutable ZIP."""
    sidecar = archive.with_name(archive.stem + ".config-v1.json")
    envelope = {"schema": "pocket-backup-config-sidecar-v1", "archive_sha256": archive_sha,
                "binding": binding}
    digest = immutable_write(sidecar, canonical_bytes(envelope))
    return {"config_sidecar": sidecar.name, "config_sidecar_sha256": digest}


def verify_sidecar(sidecar, *, run_id, source_manifest_sha256, archive_sha256, sidecar_sha256):
    sidecar = Path(sidecar)
    _safe_path(sidecar)
    data = sidecar.read_bytes()
    if sha(data) != sidecar_sha256:
        raise ValueError("configuration sidecar SHA-256 mismatch")
    envelope = json.loads(data)
    if (not isinstance(envelope, dict) or envelope.get("schema") != "pocket-backup-config-sidecar-v1"
            or envelope.get("archive_sha256") != archive_sha256):
        raise ValueError("configuration sidecar ZIP identity mismatch")
    return validate_binding(envelope.get("binding"), run_id, source_manifest_sha256)
