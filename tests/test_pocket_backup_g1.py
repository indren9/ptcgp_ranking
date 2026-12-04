"""Prepared G1 regression cases. DO NOT EXECUTE until owner-authorized G2."""
from pathlib import Path
from types import SimpleNamespace
import hashlib

import pytest

from storage import pocket_backup as pb


RUN = "limitless-api-live-20261204T081520246241Z"


@pytest.fixture
def roots(tmp_path: Path):
    raw = tmp_path / "source"
    (raw / "runs" / RUN).mkdir(parents=True)
    (raw / "runs" / RUN / "manifest.json").write_text(
        '{"fake":"manifest"}', encoding="utf-8"
    )
    archives = tmp_path / "archives"
    archives.mkdir()
    stage = tmp_path / "stage"
    stage.mkdir()
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    return raw, pb.PocketBackupSettings(archives, stage, receipts)


def _fake_validation(monkeypatch):
    monkeypatch.setattr(pb, "_validate_pocket_live", lambda root, rid: {
        "run_id": rid, "scope": {"catalog_version": "historical", "game": "POCKET"},
        "selection": {"tournament_ids": ["one"]},
        "acquisition_started_at": "2026-12-04T08:15:20Z",
        "software": {"git_revision": "a" * 40},
    })


def test_invalid_original_raw_is_a_hard_failure(roots):
    raw, settings = roots
    (raw / "runs" / RUN / "manifest.json").unlink()
    with pytest.raises(pb.PocketRawIntegrityError):
        pb.archive_pocket_run(raw, RUN, settings)
    assert list((settings.receipt_root / RUN).glob("*.json"))


def test_missing_destination_is_independent_hold(monkeypatch, roots):
    raw, settings = roots
    _fake_validation(monkeypatch)
    settings.archive_root.rmdir()
    record = pb.archive_pocket_run(raw, RUN, settings)
    assert record["status"] == "ARCHIVE_HOLD"
    assert record["backup_exit_code"] != 0
    assert (raw / "runs" / RUN / "manifest.json").is_file()


def test_normal_backup_preserves_run_and_cloud_pending(monkeypatch, roots):
    raw, settings = roots
    _fake_validation(monkeypatch)
    original = (raw / "runs" / RUN / "manifest.json").read_bytes()
    writes = []

    def persist(root, run_id, store, **kwargs):
        writes.append((Path(root), run_id, store.root))
        return SimpleNamespace(file_count=3, total_bytes=1024)

    def back_up(store, archive_root, run_id):
        destination = archive_root / (run_id + ".zip")
        destination.write_bytes(b"fixture-zip")
        return SimpleNamespace(path=destination)

    monkeypatch.setattr(pb, "persist_canonical_raw_run", persist)
    monkeypatch.setattr(pb, "backup_run", back_up)
    record = pb.archive_pocket_run(raw, RUN, settings)
    assert record["status"] == "CLOUD_PENDING"
    assert record["local_backup"] == "PASS"
    assert record["cloud_backup"] == "PENDING"
    assert record["backup_exit_code"] == 30
    assert writes[0][0] == raw and writes[0][1] == RUN
    assert not writes[0][2].exists()  # ephemeral content-addressed staging
    assert (raw / "runs" / RUN / "manifest.json").read_bytes() == original


@pytest.mark.parametrize("exception,expected", [
    (ValueError("archive conflict"), "ARCHIVE_HOLD"),
    (FileExistsError("partial zip"), "ARCHIVE_HOLD"),
    (OSError("disk full"), "ARCHIVE_ERROR"),
])
def test_archive_failures_do_not_mutate_canonical_raw(
    monkeypatch, roots, exception, expected
):
    raw, settings = roots
    _fake_validation(monkeypatch)
    original = (raw / "runs" / RUN / "manifest.json").read_bytes()
    monkeypatch.setattr(
        pb, "persist_canonical_raw_run",
        lambda *args, **kwargs: SimpleNamespace(file_count=3, total_bytes=1024),
    )

    def fails(*args, **kwargs):
        raise exception

    monkeypatch.setattr(pb, "backup_run", fails)
    receipt = pb.archive_pocket_run(raw, RUN, settings)
    assert receipt["status"] == expected
    assert receipt["backup_exit_code"] != 0
    assert (raw / "runs" / RUN / "manifest.json").read_bytes() == original


def test_readback_failure_of_original_blocks(monkeypatch, roots):
    raw, settings = roots
    original = (raw / "runs" / RUN / "manifest.json").read_bytes()
    calls = []

    def validation(*args):
        calls.append(1)
        if len(calls) == 2:
            raise ValueError("canonical payload changed")
        return {"scope": {"game": "POCKET"}}

    monkeypatch.setattr(pb, "_validate_pocket_live", validation)
    monkeypatch.setattr(
        pb, "persist_canonical_raw_run",
        lambda *args, **kwargs: SimpleNamespace(file_count=3, total_bytes=1024),
    )

    def back_up(store, archive_root, run_id):
        path = archive_root / (run_id + ".zip")
        path.write_bytes(b"fixture")
        return SimpleNamespace(path=path)

    monkeypatch.setattr(pb, "backup_run", back_up)
    with pytest.raises(pb.PocketRawIntegrityError):
        pb.archive_pocket_run(raw, RUN, settings)
    assert (raw / "runs" / RUN / "manifest.json").read_bytes() == original


def test_restore_needs_independent_archive_hash(roots):
    _, settings = roots
    archive = settings.archive_root / (RUN + ".zip")
    archive.write_bytes(b"not-a-valid-zip")
    with pytest.raises(ValueError, match="ZIP SHA-256"):
        pb.restore_pocket_run_isolated(
            archive, run_id=RUN, expected_archive_sha256="0" * 64,
            destination_root=settings.staging_root / "restored",
        )
    assert not (settings.staging_root / "restored").exists()


def test_restore_never_overwrites_existing_root(roots):
    _, settings = roots
    archive = settings.archive_root / (RUN + ".zip")
    destination = settings.staging_root / "existing"
    destination.mkdir()
    with pytest.raises(ValueError, match="must not already exist"):
        pb.restore_pocket_run_isolated(
            archive, run_id=RUN, expected_archive_sha256="0" * 64,
            destination_root=destination,
        )


def test_historical_replay_requires_true_lineage(monkeypatch, roots):
    raw, _ = roots
    _fake_validation(monkeypatch)
    readiness = pb.historical_replay_gate(
        raw, RUN, source_revision="unknown", effective_profile_sha256=None,
        historical_catalog_version="historical",
    )
    assert readiness["status"] == "ACQUISITION_REPLAY_ONLY_FULL_RANKING_HOLD"
    assert not readiness["required"]["matching_source_revision"]


def test_cli_rejects_unpaired_backup_flags():
    from cli.deck_ranking import _run_command, build_parser
    options = build_parser().parse_args([
        "run", "--pocket-backup-dir", "unused"
    ])
    with pytest.raises(ValueError, match="require --private-pocket-backup"):
        _run_command(options)


def test_cli_rejects_offline_option_without_any_network():
    from cli.deck_ranking import _run_command, build_parser
    options = build_parser().parse_args([
        "run", "--private-pocket-backup", "--skip-scrape",
        "--pocket-backup-dir", "a", "--pocket-backup-stage", "b",
        "--pocket-backup-receipts", "c",
    ])
    with pytest.raises(ValueError, match="LIVE acquisition"):
        _run_command(options)


def test_frozen_offline_replay_args_never_recompute_current_scope(monkeypatch, roots):
    raw, _ = roots
    manifest = {
        "schema_version": "1",
        "scope": {
            "policy_id": "original-policy", "game": "POCKET",
            "format": "STANDARD", "set_code": "C1", "set_name": "Original",
            "start": "2026-10-29T01:00:00Z",
            "end": "2027-01-01T01:00:00Z",
            "catalog_version": "pocket-releases-2026-11-19-v4",
        },
        "acquisition_started_at": "2026-12-04T08:15:20Z",
    }
    monkeypatch.setattr(pb, "_validate_pocket_live", lambda *args: manifest)
    kwargs = pb.frozen_pocket_acquisition_replay_kwargs(raw, RUN)
    assert kwargs["execution_mode"] == "offline"
    assert kwargs["replay_run_id"] == RUN
    assert kwargs["set_code"] == "C1"
    assert kwargs["resolved_scope"].catalog_version == manifest["scope"]["catalog_version"]
    assert kwargs["acquisition_started_at"].isoformat().startswith("2026-12-04T08:15:20")

def _real_fixture(tmp_path):
    import json
    from test_object_store import _write_json
    from test_b9_production_integration import FakeClient, CATALOG_PATH, STARTED, NOW
    from pipelines.limitless_api_acquisition import run_limitless_api_acquisition
    raw = tmp_path / "source"
    run_limitless_api_acquisition(game="POCKET", format="STANDARD", set_mode="code", set_code="B3b",
        acquisition_started_at=STARTED, execution_mode="live", raw_store_root=raw,
        release_catalog=CATALOG_PATH, client=FakeClient(), run_id=RUN,
        software_git_revision="deadbeef", reuse_latest_raw=False, now_fn=lambda: NOW)
    rp = raw / "runs" / RUN
    mp = rp / "manifest.json"
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    row = dict(manifest["raw"]["snapshot_refs"][0])
    old = raw / row["relative_path"]
    name = row["payload_type"].split(":", 1)[1]
    row["relative_path"] = row["relative_path"].replace("catalog/" + name + "/", "catalog/extra/")
    row["payload_type"] = "catalog:extra"
    new = raw / row["relative_path"]
    new.parent.mkdir(parents=True)
    new.write_bytes(old.read_bytes())
    meta = json.loads((old.parent / "metadata.json").read_text(encoding="utf-8"))
    meta["catalog_name"] = "extra"
    _write_json(new.parent / "metadata.json", meta)
    manifest["raw"]["snapshot_refs"].append(row)
    _write_json(mp, manifest)
    rr = json.loads((rp / "raw_refs.json").read_text(encoding="utf-8"))
    rr["raw_refs"].append(row)
    _write_json(rp / "raw_refs.json", rr)
    diag = json.loads((rp / "diagnostics.json").read_text(encoding="utf-8"))
    diag["raw_ref_count"] += 1
    _write_json(rp / "diagnostics.json", diag)
    settings = pb.PocketBackupSettings(*(tmp_path / name for name in ("archive", "stage", "receipts")))
    for path in (settings.archive_root, settings.staging_root, settings.receipt_root):
        path.mkdir()
    return raw, settings


def test_real_shared_blob_backup_restore_and_retry(tmp_path):
    import json
    from zipfile import ZipFile
    raw, settings = _real_fixture(tmp_path)
    receipt = pb.archive_pocket_run(raw, RUN, settings)
    assert receipt["status"] == "CLOUD_PENDING", receipt
    archive = settings.archive_root / (RUN + ".zip")
    before = archive.read_bytes()
    with ZipFile(archive) as z:
        index = json.loads(z.read(pb._run_manifest_key(pb.DEFAULT_KEY_PREFIX, RUN)))
        assert len({r["object_key"] for r in index["files"]}) < len(index["files"])
        assert z.testzip() is None
    again = pb.archive_pocket_run(raw, RUN, settings)
    assert again["status"] == "CLOUD_PENDING"
    assert again["archive_sha256"] == receipt["archive_sha256"]
    assert archive.read_bytes() == before
    restored = tmp_path / "restore"
    result = pb.restore_pocket_run_isolated(archive, run_id=RUN, expected_archive_sha256=receipt["archive_sha256"], destination_root=restored)
    assert result["source_revision"] == "deadbeef"
    for r in index["files"]:
        assert (restored / r["relative_path"]).read_bytes() == (raw / r["relative_path"]).read_bytes()
    assert not list(restored.rglob("latest.json"))


@pytest.mark.parametrize("defect", ["duplicate_path", "conflicting_shared", "duplicate_member", "extra_member", "missing_member", "extra_path", "unsafe_path", "missing_path"])
def test_real_archive_rejects_bad_index(tmp_path, defect):
    import json
    from zipfile import ZipFile
    raw, settings = _real_fixture(tmp_path)
    receipt = pb.archive_pocket_run(raw, RUN, settings)
    assert receipt["status"] == "CLOUD_PENDING"
    archive = settings.archive_root / (RUN + ".zip")
    key = pb._run_manifest_key(pb.DEFAULT_KEY_PREFIX, RUN)
    with ZipFile(archive) as z:
        files = {k: z.read(k) for k in z.namelist()}
    index = json.loads(files[key])
    duplicate = dict(index["files"][0])
    if defect == "duplicate_path":
        index["files"].append(duplicate)
    elif defect == "conflicting_shared":
        duplicate["relative_path"] = "extra/file.json"
        duplicate["size"] += 1
        index["files"].append(duplicate)
    elif defect == "extra_path":
        duplicate["relative_path"] = "unexpected/file.json"
        index["files"].append(duplicate)
    elif defect == "unsafe_path":
        duplicate["relative_path"] = "../outside.json"
        index["files"].append(duplicate)
    elif defect == "missing_path":
        index["files"].remove(index["files"][0])
    elif defect == "extra_member":
        files["extra"] = b"unexpected"
    elif defect == "missing_member":
        files.pop(index["files"][0]["object_key"])
    files[key] = json.dumps(index).encode()
    corrupt = tmp_path / "corrupt.zip"
    with ZipFile(corrupt, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
        if defect == "duplicate_member":
            with pytest.warns(UserWarning):
                z.writestr(key, files[key])
    with pytest.raises((ValueError, KeyError)):
        pb.restore_pocket_run_isolated(corrupt, run_id=RUN, expected_archive_sha256=pb._file_sha256(corrupt), destination_root=tmp_path / "restore")
    assert not (tmp_path / "restore").exists()


def test_original_wrong_game_never_archived(tmp_path):
    import json
    from test_object_store import _write_json
    raw, settings = _real_fixture(tmp_path)
    mp = raw / "runs" / RUN / "manifest.json"
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    manifest["scope"]["game"] = "PTCG"
    _write_json(mp, manifest)
    with pytest.raises(pb.PocketRawIntegrityError):
        pb.archive_pocket_run(raw, RUN, settings)
    assert not list(settings.archive_root.iterdir())


def test_nested_provenance_no_false_config_claim(tmp_path):
    raw, _ = _real_fixture(tmp_path)
    r = pb.historical_replay_gate(raw, RUN, source_revision="deadbeef", effective_profile_sha256="a"*64, historical_catalog_version=pb._validate_pocket_live(raw, RUN)["scope"]["catalog_version"])
    assert r["required"]["matching_source_revision"]
    assert not r["required"]["original_effective_profile_identified"]
    assert r["status"] == "ACQUISITION_REPLAY_ONLY_FULL_RANKING_HOLD"


def test_failed_receipt_independent_of_valid_raw(tmp_path):
    raw, settings = _real_fixture(tmp_path)
    settings.receipt_root.rmdir()
    record = pb.archive_pocket_run(raw, RUN, settings)
    assert record["status"] == "ARCHIVE_ERROR"
    assert record["receipt_path"] is None
    assert pb._validate_pocket_live(raw, RUN)["run_id"] == RUN


@pytest.mark.parametrize("defect", ["metadata_hash", "metadata_identity", "raw_refs", "diagnostics"])
def test_real_metadata_integrity_fail_closed(tmp_path, defect):
    import json
    from test_object_store import _write_json
    raw, settings = _real_fixture(tmp_path)
    rp = raw / "runs" / RUN
    m = json.loads((rp / "manifest.json").read_text(encoding="utf-8"))
    if defect.startswith("metadata"):
        ref = next(x for x in m["raw"]["snapshot_refs"] if x.get("tournament_id"))
        path = (raw / ref["relative_path"]).parent / "metadata.json"
        obj = json.loads(path.read_text(encoding="utf-8"))
        if defect == "metadata_hash":
            obj["payload_hashes"][ref["payload_type"]] = "0"*64
        else:
            obj["snapshot_id"] = "0"*64
    elif defect == "raw_refs":
        path = rp / "raw_refs.json"
        obj = json.loads(path.read_text(encoding="utf-8"))
        obj["raw_refs"].pop()
    else:
        path = rp / "diagnostics.json"
        obj = json.loads(path.read_text(encoding="utf-8"))
        obj["execution_mode"] = "offline"
    _write_json(path, obj)
    with pytest.raises(pb.PocketRawIntegrityError):
        pb.archive_pocket_run(raw, RUN, settings)
    assert not list(settings.archive_root.iterdir())

@pytest.mark.parametrize("game,source,mode,private,run_scrape", [
    ("PTCG", "tournament_api", "live", True, True),
    ("POCKET", "legacy_html", "live", True, True),
    ("POCKET", "tournament_api", "offline", True, True),
    ("POCKET", "tournament_api", "shadow", True, True),
    ("POCKET", "tournament_api", "live", False, True),
    ("POCKET", "tournament_api", "live", True, False),
])
def test_pipeline_opt_in_rejects_non_private_live(tmp_path, monkeypatch, game, source, mode, private, run_scrape):
    import yaml
    from pipelines import deck_ranking as production
    cfg = {"source": {"game": game, "acquisition": source, "tournament_api": {"execution_mode": mode}},
           "publication": {"onedrive": {"enabled": private}},
           "paths": {"output_dir": str(tmp_path / "outputs")}}
    cp = tmp_path / "config.yaml"
    cp.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    def forbidden(*args, **kwargs):
        pytest.fail("acquisition invoked despite invalid backup opt-in")
    monkeypatch.setattr(production, "run_limitless_api_acquisition", forbidden)
    monkeypatch.setattr(production, "_scrape_decklists_and_matchups", forbidden)
    settings = pb.PocketBackupSettings(*(tmp_path / name for name in ("archive", "stage", "receipt")))
    with pytest.raises(ValueError, match="private Pocket RAW backup requires"):
        production.run_deck_ranking(base_dir=tmp_path, config_path=cp, run_scrape=run_scrape,
            run_core=False, configure_logs=False, private_pocket_backup=settings)
    assert not settings.archive_root.exists()


def test_pipeline_real_archive_integration_and_prior_output_protection(tmp_path, monkeypatch):
    import yaml
    from datetime import datetime
    from pipelines import deck_ranking as production
    from pipelines.limitless_api_acquisition import run_limitless_api_acquisition
    from test_b9_production_integration import FakeClient, CATALOG_PATH, STARTED, NOW, _write_config, REPO_ROOT
    raw = tmp_path / "raw"
    seeded = run_limitless_api_acquisition(game="POCKET", format="STANDARD", set_mode="code", set_code="B3b",
        acquisition_started_at=STARTED, execution_mode="live", raw_store_root=raw,
        release_catalog=CATALOG_PATH, client=FakeClient(), run_id=RUN, software_git_revision="fixture",
        reuse_latest_raw=False, now_fn=lambda: NOW)
    config_path = _write_config(tmp_path, acquisition="tournament_api", api={
        "execution_mode": "live", "raw_store_root": str(raw),
        "cache_root": str(tmp_path / "cache"), "release_catalog": str(CATALOG_PATH)})
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    cfg["publication"] = {"onedrive": {"enabled": True}}
    config_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    settings = pb.PocketBackupSettings(*(tmp_path / name for name in ("archive", "stage", "receipt")))
    for path in (settings.archive_root, settings.staging_root, settings.receipt_root):
        path.mkdir()
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return STARTED if tz else STARTED.replace(tzinfo=None)
    monkeypatch.setattr(production, "datetime", FixedDateTime)
    def acquire(**kwargs):
        assert kwargs["execution_mode"] == "live"
        assert kwargs["raw_store_root"] == raw
        return seeded
    monkeypatch.setattr(production, "run_limitless_api_acquisition", acquire)
    def run(opt=None):
        return production.run_deck_ranking(base_dir=REPO_ROOT, config_path=config_path,
            run_scrape=True, run_core=True, run_mars=False, configure_logs=False, private_pocket_backup=opt)
    no_backup = run()
    assert not list(settings.archive_root.iterdir())
    assert "pocket_backup" not in no_backup.diagnostics
    good = run(settings)
    assert good.diagnostics["pocket_backup"]["status"] == "CLOUD_PENDING"
    for name in ("score_flat", "wr_matrix", "n_dir_matrix"):
        assert no_backup.frames[name].equals(good.frames[name])
    archive = settings.archive_root / (RUN + ".zip")
    zip_hash = pb._file_sha256(archive)
    # Valid RAW + independent archive collision must leave Core numerically identical.
    conflict = tmp_path / "conflict"
    conflict.mkdir()
    target = conflict / archive.name
    target.write_bytes(b"partial")
    bad = run(pb.PocketBackupSettings(conflict, settings.staging_root, settings.receipt_root))
    assert bad.diagnostics["pocket_backup"]["status"] == "ARCHIVE_HOLD"
    assert target.read_bytes() == b"partial"
    for name in ("score_flat", "wr_matrix", "n_dir_matrix"):
        assert good.frames[name].equals(bad.frames[name])
    # Backup has completed before downstream stage, even when downstream fails.
    original_bridge = production.bridge_tournament_api_frames
    def downstream_failure(*args, **kwargs):
        assert pb._file_sha256(archive) == zip_hash
        raise RuntimeError("downstream failure")
    monkeypatch.setattr(production, "bridge_tournament_api_frames", downstream_failure)
    with pytest.raises(RuntimeError, match="downstream failure"):
        run(settings)
    monkeypatch.setattr(production, "bridge_tournament_api_frames", original_bridge)
    before = {p: p.read_bytes() for p in (tmp_path / "outputs").rglob("*") if p.is_file()}
    assert before
    manifest = pb._validate_pocket_live(raw, RUN)
    raw_ref = raw / manifest["raw"]["snapshot_refs"][0]["relative_path"]
    raw_ref.write_bytes(b"corrupt")
    with pytest.raises(pb.PocketRawIntegrityError):
        run(settings)
    assert all(p.read_bytes() == data for p, data in before.items())
    assert pb._file_sha256(archive) == zip_hash


def test_cloud_readback_is_independent_and_metadata_is_not_content_proof():
    receipt = {"local_backup": "PASS", "archive_bytes": 100, "archive_sha256": "a"*64}
    before = dict(receipt)
    assert pb.classify_cloud_readback(receipt, authenticated=False)["status"] == "CLOUD_PENDING"
    metadata = dict(authenticated=True, remote_size=100, local_quickxor="fixture", remote_quickxor="fixture")
    pending = pb.classify_cloud_readback(receipt, **metadata)
    assert pending["metadata_verification"] == "PASS" and pending["status"] == "CLOUD_PENDING"
    for extra in ({"readback_error": True}, {"downloaded_sha256": "b"*64}):
        failed = pb.classify_cloud_readback(receipt, **metadata, **extra)
        assert failed["status"] == "CLOUD_ERROR" and failed["local_backup"] == "PASS"
        assert failed["ranking_status"] == "NOT_EVALUATED_BY_BACKUP"
    assert pb.classify_cloud_readback(receipt, authenticated=True, remote_size=99)["status"] == "CLOUD_ERROR"
    assert pb.classify_cloud_readback(receipt, **metadata, downloaded_sha256="a"*64)["status"] == "CLOUD_PASS"
    assert receipt == before
