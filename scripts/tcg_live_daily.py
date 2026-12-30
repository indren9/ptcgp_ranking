"""Private daily TCG controller, distinct from all public publication paths.

Use the existing dedicated launcher/mutex after separate activation approval.
The sandbox CLI never resolves or writes the real OneDrive destination.
"""
from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import time
from uuid import uuid4

import yaml

from pipelines.deck_ranking import run_deck_ranking, InsufficientRankingDataError
from pipelines.limitless_api_acquisition import run_limitless_api_acquisition
from scripts.automatic_completed_meta_rollover import (
    ReplayEvidence, RolloverLock, validate_exact_offline_replay,
)
from scripts.latest_completed_meta_producer import build_bundle, _find_casefold_file
from scripts.tcg_live_latest_completed import window_dict
from scripts.tcg_live_latest_completed_job import (
    _api_config, _eligibility, _git_revision, _load_config,
    _write_offline_config, run_job,
)
from scripts.tcg_live_provisional_current import (
    _matching_candidates, stage, verify_staged_plan, ProvisionalGateError,
    historical_outside_catalog,
)
from scripts.tcg_live_identity_bind import build_bound_stage, exact_catalog_match, SET_PAGE
from sources.limitless.tournament_api.object_store import (
    persist_canonical_raw_run, restore_canonical_raw_run, validate_local_run_evidence,
)
from sources.limitless.tournament_api.release_catalog import (
    load_release_catalog_snapshot, resolve_release, scope_for_release, parse_utc_datetime,
)
from storage.routing import base_for_expansion
from storage.tcg_private_current import latest_current, publish_current, sha
from storage.tcg_private_raw import (
    PersistentLocalRawStore, RawArchive, backup_run, private_raw_roots, verify_archive, _safe_path,
)


def _utc(value):
    return parse_utc_datetime(value, field_name="daily boundary")


def _stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def _roots(repo, work, sandbox):
    if sandbox is None:
        raw, backup = private_raw_roots(repo)
        ranking = backup.parent / "Ranking"
        _safe_path(ranking)
        return raw, backup, ranking
    root = Path(sandbox).resolve()
    _safe_path(Path(sandbox).absolute())
    if any("onedrive" in part.casefold() for part in work.parts):
        raise ValueError("sandbox work root cannot be in OneDrive")
    if root == repo or root.is_relative_to(repo) or repo.is_relative_to(root):
        raise ValueError("sandbox must be separate from checkout")
    if any("onedrive" in part.casefold() for part in root.parts):
        raise ValueError("sandbox cannot be in OneDrive")
    return root / "raw", root / "backup", root / "ranking"


def _seed(raw, backup, store, run_id, *, expected=None):
    """Bootstrap/recovery from a verified independent archive, never relabel."""
    from storage.tcg_private_current import RUN_ID
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("invalid seed run id")
    acquisition = raw / "acquisition"
    if acquisition.exists():
        raise ValueError("seed is only allowed when acquisition store is absent")
    zip_path = backup / (run_id + ".zip")
    if expected is not None:
        if sha(zip_path) != expected["backup_sha256"]:
            raise ValueError("RAW backup differs from CURRENT receipt")
        archive = RawArchive(zip_path)
    else:
        archive = verify_archive(zip_path, store, run_id)
    stage_root = raw / (".seed-" + uuid4().hex)
    restored = restore_canonical_raw_run(stage_root, run_id, archive)
    manifest = validate_local_run_evidence(stage_root, run_id)
    if manifest["scope"]["game"] != "PTCG" or manifest["scope"]["format"] != "STANDARD":
        raise ValueError("incompatible RAW seed")
    if manifest["eligibility"]["allowed_platforms"] != ["PTCGL"]:
        raise ValueError("RAW seed eligibility mismatch")
    if expected is not None and restored.source_manifest_sha256 != expected["raw_manifest_sha256"]:
        raise ValueError("RAW seed manifest differs from CURRENT receipt")
    persist_canonical_raw_run(stage_root, run_id, store)
    stage_root.rename(acquisition)
    return manifest


def _fetch_binding_reference(work):
    """One bounded GET of the identity reference, never tournament data."""
    import requests
    limit = 8 * 1024 * 1024
    try:
        with requests.get(SET_PAGE, timeout=20, allow_redirects=False, stream=True,
                          headers={"User-Agent":"MARS-TCG-Live-Identity/1.0"}) as response:
            if response.status_code != 200 or response.url != SET_PAGE:
                raise ProvisionalGateError("identity reference HTTP status/URL not verified")
            data = bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                data.extend(chunk)
                if len(data) > limit:
                    raise ProvisionalGateError("identity reference exceeds size bound")
        data.decode("utf-8")
    except (requests.RequestException, UnicodeError) as exc:
        raise ProvisionalGateError("identity reference fetch failed") from exc
    path = work / "limitless-cards-reference.html"
    with path.open("xb") as out:
        out.write(data)
    receipt = {"source_url":SET_PAGE, "retrieved_at":_stamp(datetime.now(UTC)),
               "sha256":sha(path), "bytes":len(data)}
    (work / "identity-reference-receipt.json").write_text(json.dumps(receipt,indent=2),encoding="utf-8")
    return path


def _catalog_for_current(repo, work, catalog, started, observer_report, cards_html,
                         fetch_reference=False):
    """Use the accepted canonical catalog or the existing sealed R3 stage.
    No candidate catalog is promoted by the daily job.
    """
    from official_release_observer.storage import Store
    receipt = Store().receipts()
    if observer_report is None and receipt:
        observer_report = Store().root / "reviews" / (receipt[-1]["review_digest"] + ".json")
    if observer_report is None:
        if cards_html is not None:
            raise ProvisionalGateError("binding requires verified observer evidence")
        return catalog, False
    report = json.loads(Path(observer_report).read_text(encoding="utf-8"))
    candidates = _matching_candidates(report, Path(observer_report))
    base = load_release_catalog_snapshot(catalog)
    # Compare with the released window, not with a successor catalogued ahead.
    released = resolve_release(base, mode="auto", acquisition_started_at=started)
    # A revised accepted boundary is not a new expansion.
    catalog_document = json.loads(Path(catalog).read_text(encoding="utf-8"))
    mapped = {row.code: row for row in base.releases}
    known_sources = Store().latest()
    for entry in catalog_document.get("candidate_provenance", {}).get("evidence", []):
        if entry["code"] not in mapped:
            continue
        observed = known_sources.get(entry["source_url"])
        if observed is None:
            if report.get("coverage", {}).get("daily_policy"):
                raise ProvisionalGateError("accepted release source missing from fresh coverage")
            continue
        if (observed["authority"] != "PASS" or observed["state"] != "EXACT"
                or _utc(observed["time"]["calculated_utc"]) != mapped[entry["code"]].release_datetime):
            raise ProvisionalGateError("accepted boundary source changed; review required")
    future = []
    for c in candidates:
        if c.get("expansion") and c.get("state") in {"OFFICIAL_CONFLICT", "QUARANTINED", "CANONICAL_PENDING", "DATE_CONFIRMED"}:
            if c.get("state") == "QUARANTINED" or not historical_outside_catalog(c, base.releases[0].release_datetime):
                raise ProvisionalGateError("unresolved official expansion evidence; review required")
        ts = c.get("accepted_exact_timestamp")
        if c.get("state") == "MACHINE_VERIFIED" and ts and _utc(ts) > released.release_datetime:
            future.append(_utc(ts))
    if not future or min(future) > started:
        return catalog, False
    if len(future) != 1:
        raise ProvisionalGateError("multiple new boundaries require review")
    plan = stage(repo_root=repo, work_root=work / "provisional", report_path=Path(observer_report), catalog_path=catalog)
    plan_path = Path(plan["stage_root"]) / "provisional_plan.json"
    verified = verify_staged_plan(repo_root=repo, plan_path=plan_path)
    if cards_html is None and fetch_reference:
        try:
            cards_html = _fetch_binding_reference(work)
        except ProvisionalGateError as exc:
            (work / "identity-binding-hold.json").write_text(
                json.dumps({"status":"HOLD_TEMP", "reason":str(exc)}),encoding="utf-8")
    if cards_html is not None:
        # A missing/ambiguous code does not invalidate the verified temporal
        # event; retain TEMP. Integrity failures in the bound-stage builder
        # are not suppressed.
        try:
            exact_catalog_match(Path(cards_html).read_text(encoding="utf-8"), verified["official_name"])
        except ProvisionalGateError as exc:
            (work / "identity-binding-hold.json").write_text(
                json.dumps({"status":"HOLD_TEMP", "reason":str(exc)}),encoding="utf-8")
            return Path(verified["stage_catalog"]), True
        bound = build_bound_stage(repo_root=repo, work_root=work / "provisional",
                                  plan_path=plan_path, cards_html_path=Path(cards_html))
        return Path(bound["catalog_path"]), True
    return Path(verified["stage_catalog"]), True


def run_current(*, repo, job, raw, backup, ranking, catalog, started,
                provisional=False, client=None, defer_publication=True, scope_mode="auto"):
    """Acquire and stage one observation; only the controller may promote it."""
    if not defer_publication:
        raise ValueError("publication requires independent boundary verification")
    t0 = time.perf_counter()
    profile = repo / "config/tcg.yaml"
    profile_sha, catalog_sha = sha(profile), sha(catalog)
    cfg = _load_config(profile)
    api = _api_config(cfg)
    if scope_mode != "auto" and not (provisional and scope_mode == "latest_completed"):
        raise ValueError("closed staged scope requires provisional rollover")
    release = resolve_release(load_release_catalog_snapshot(catalog), mode=scope_mode,
                              acquisition_started_at=started)
    scope = scope_for_release(release, acquisition_started_at=started, game="PTCG",
                              format="STANDARD", policy_id=api["scope_policy_id"])
    window = {**window_dict(release), "end": _stamp(scope.end_datetime)}
    # A successor may be catalogued before its release: the window stays open until then.
    closed = release.next_release_datetime is not None and release.next_release_datetime <= started
    if not provisional and (release.code.startswith("TMP-") or closed):
        raise ValueError("CURRENT must be an open canonical window")
    acquisition = raw / "acquisition"
    _safe_path(acquisition)
    rid = "limitless-api-live-" + started.strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid4().hex[:8]
    revision = _git_revision(repo)
    live = run_limitless_api_acquisition(
        game="PTCG", format="STANDARD", set_mode="code", set_code=release.code,
        resolved_scope=scope,
        acquisition_started_at=started, execution_mode="live", raw_store_root=acquisition,
        release_catalog=catalog, cache_root=raw / "cache",
        cache_ttl_min=float(api["cache_ttl_min"]),
        min_request_interval_seconds=float(api["min_request_interval_seconds"]),
        eligibility=_eligibility(api), run_id=rid, software_git_revision=revision,
        discovery_page_size=int(api["discovery_page_size"]),
        discovery_max_pages=int(api["discovery_max_pages"]),
        reuse_latest_raw=bool(api["reuse_latest_raw"]), client=client,
    )
    acquired = time.perf_counter()
    live_manifest = acquisition / "runs" / rid / "manifest.json"
    manifest = validate_local_run_evidence(acquisition, rid)
    expected = {"game":"PTCG","format":"STANDARD","set_code":window["code"],
                "set_name":window["name"],"start":window["start"],"end":window["end"],
                "catalog_version":window["catalog_version"],"policy_id":api["scope_policy_id"]}
    if manifest["scope"] != expected or manifest["selection"]["failures"]:
        raise ValueError("CURRENT scope/selection failed QA")
    diag = live.diagnostics
    metrics = {k: diag.get(k) for k in (
        "selected_tournament_count", "tournaments_discovered", "tournaments_new",
        "tournaments_recent_refetched", "tournaments_stable_reused",
        "tournaments_conservative_refetched", "reused_tournament_snapshots",
        "settled_details_reused",
        "tournaments_final_reread", "final_reread_failures",
        "network_calls", "cache_hits", "effective_cache_ttl_min",
        "stability_horizon_hours", "contract_hashes",
    )}
    metrics["acquisition_seconds"] = acquired - t0
    metrics["http_responses"] = len(manifest["rate_limit_observations"])
    metrics["measurement_mode"] = "LIVE_HTTP" if client is None else "SANDBOX_FIXTURE"
    if client is not None and hasattr(client, "calls"):
        metrics["fixture_calls"] = len(client.calls)
    metrics["stable_payload_gets_avoided"] = 3 * int(diag["tournaments_stable_reused"])
    backend = PersistentLocalRawStore(raw)
    persisted = persist_canonical_raw_run(acquisition, rid, backend)
    archive = backup_run(backend, backup, rid)
    evidence = {"raw_manifest_sha256": persisted.source_manifest_sha256,
                "source_config_sha256": profile_sha, "catalog_sha256": catalog_sha,
                "backup_sha256": sha(backup / (rid + ".zip")),
                "raw_files": persisted.file_count, "raw_bytes": persisted.total_bytes,
                "source_revision": revision, "metrics": metrics}
    if not manifest["selection"]["included_count"]:
        return {"action":"NO_ELIGIBLE_DATA", "run_id":rid, "evidence":evidence}
    replay_raw = job / "raw-replay"
    restore_canonical_raw_run(replay_raw, rid, archive)
    offline = _write_offline_config(source_config=profile, destination=job / "effective.yaml",
        raw_root=replay_raw, cache_root=job / "cache-offline", output_root=job / "outputs",
        release_catalog=catalog, replay_run_id=rid, completed_code=release.code)
    cfg = yaml.safe_load(offline.read_text(encoding="utf-8"))
    cfg["publication"]["onedrive"]["enabled"] = False
    offline.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")
    try:
        result = run_deck_ranking(base_dir=repo, config_path=offline, output_dir=job / "outputs",
            run_scrape=True, run_core=True, run_mars=True, run_heatmap=False, run_report=False)
    except InsufficientRankingDataError:
        return {"action":"INSUFFICIENT_RANKING_DATA", "run_id":rid, "evidence":evidence}
    replay_id = result.diagnostics["tournament_api_run_id"]
    replay = ReplayEvidence(source_run=base_for_expansion(result.paths.outputs, result.expansion),
        manifest_path=replay_raw / "runs" / replay_id / "manifest.json",
        diagnostics_path=replay_raw / "runs" / replay_id / "diagnostics.json")
    validate_exact_offline_replay(live_manifest, replay)
    if (sha(live_manifest) != persisted.source_manifest_sha256
            or sha(profile) != profile_sha or sha(catalog) != catalog_sha):
        raise ValueError("CURRENT source or catalog changed during observation")
    evidence.update(replay_run_id=replay_id, replay_manifest_sha256=sha(replay.manifest_path),
                    effective_yaml_sha256=sha(offline), replay_network_calls=0,
                    mars_rows=result.diagnostics["mars_rows"])
    if provisional:
        return {"action":("PROVISIONAL_COMPLETED_RESULT_ONLY" if scope_mode == "latest_completed"
                          else "PROVISIONAL_RESULT_ONLY"), "run_id":rid, "window":window,
                "evidence":evidence, "output":str(replay.source_run)}
    evidence["elapsed_before_publish_seconds"] = time.perf_counter() - t0
    evidence["staged_input_hashes"] = _staged_hashes(replay.source_run)
    staged = {"action":"STAGED_KNOWN_OBSERVATION", "run_id":rid, "window":window,
              "evidence":evidence, "output":str(replay.source_run),
              "elapsed_seconds":time.perf_counter()-t0}
    return staged


def _staged_hashes(source_run):
    return {name: sha(_find_casefold_file(source_run, name)) for name in (
        "decklists/top_meta/top_meta_decklist_latest.csv",
        "matchups/raw/matchup_raw_latest.csv",
        "rankings/mars/mars_ranking_latest.csv",
        "run/run_manifest_latest.json")}


def _publish_staged(*, repo, job, raw, backup, ranking, catalog, staged, observer):
    """No new acquisition; preserve the protected producer reconciliation."""
    if observer["status"] != "VERIFIED":
        raise ValueError("CURRENT promotion requires verified boundary check")
    if staged["action"] != "STAGED_KNOWN_OBSERVATION":
        return staged
    t0 = time.perf_counter()
    rid, win, evidence = staged["run_id"], staged["window"], dict(staged["evidence"])
    evidence["boundary_check"] = dict(observer)
    live_manifest = raw / "acquisition" / "runs" / rid / "manifest.json"
    offline = job / "effective.yaml"
    replay = ReplayEvidence(source_run=Path(staged["output"]),
        manifest_path=job / "raw-replay" / "runs" / evidence["replay_run_id"] / "manifest.json",
        diagnostics_path=job / "raw-replay" / "runs" / evidence["replay_run_id"] / "diagnostics.json")
    checks = ((live_manifest, "raw_manifest_sha256"), (repo / "config/tcg.yaml", "source_config_sha256"),
              (catalog, "catalog_sha256"), (offline, "effective_yaml_sha256"),
              (replay.manifest_path, "replay_manifest_sha256"), (backup / (rid + ".zip"), "backup_sha256"))
    def verify():
        if observer["mode"] == "daily":
            from official_release_observer.storage import Store
            store = Store()
            receipts = store.receipts()
            if (not receipts or receipts[-1]["review_digest"] != observer["review_digest"]
                    or sha(job.parent / "official-observer.json") != observer["report_sha256"]):
                raise ValueError("observer evidence superseded before publication")
        if any(sha(path) != evidence[key] for path, key in checks):
            raise ValueError("staged CURRENT provenance changed before publication")
        if _git_revision(repo) != evidence["source_revision"]:
            raise ValueError("staged CURRENT revision changed")
        if _staged_hashes(replay.source_run) != evidence["staged_input_hashes"]:
            raise ValueError("staged CURRENT inputs changed")
    verify()
    validate_exact_offline_replay(live_manifest, replay)
    bundle = job / "bundle"
    build_bundle(source_run=replay.source_run, config_path=offline, bundle_dir=bundle,
                 set_code=win["code"], set_name=win["name"], acquired_on=_utc(win["end"]).date().isoformat(),
                 acquisition_manifest=live_manifest, source_revision=evidence["source_revision"],
                 game_code="PTCG", game_name="Pokémon TCG Live", meta_label="TCG Live",
                 public_prefix="private/current", current_window=True)
    verify()
    target, published = publish_current(root=ranking, bundle_dir=bundle, window=win,
                                        run_id=rid, evidence=evidence)
    return {"action":"published_current", "run_id":rid, "window":win,
            "evidence":evidence, "output":str(target), "outputs":published["outputs"],
            "elapsed_seconds":staged["elapsed_seconds"]+time.perf_counter()-t0}


def _validate_transition(prior, catalog, started):
    """Do not skip the previously observed expansion at a canonical rollover."""
    if prior is None:
        return
    old = prior[1]["window"]
    loaded = load_release_catalog_snapshot(catalog)
    current = resolve_release(loaded, mode="auto", acquisition_started_at=started)
    if current.code == old["code"]:
        if _stamp(current.release_datetime) != old["start"] or current.name != old["name"]:
            raise ValueError("CURRENT lineage changed; review required")
        if started <= _utc(old["end"]):
            raise ValueError("CURRENT observation would regress")
    else:
        completed = resolve_release(loaded, mode="latest_completed", acquisition_started_at=started)
        if (completed.code != old["code"] or completed.name != old["name"]
                or _stamp(completed.release_datetime) != old["start"]
                or completed.next_release_datetime < _utc(old["end"])):
            raise ValueError("missed or incompatible CURRENT rollover; review required")


def run_daily(*, repo_root, work_root, sandbox_root=None, seed_run=None,
              observer_report=None, cards_html=None, acquisition_started_at=None,
              client=None):
    repo, work = Path(repo_root).resolve(), Path(work_root).resolve()
    _safe_path(Path(work_root).absolute())
    if work == repo or work.is_relative_to(repo) or repo.is_relative_to(work):
        raise ValueError("work root must be isolated outside checkout")
    _safe_path(work)
    if sandbox_root is None and client is not None:
        raise ValueError("injected client only allowed in sandbox")
    raw, backup, ranking = _roots(repo, work, sandbox_root)
    started = acquisition_started_at or datetime.now(UTC)
    if started.tzinfo is None:
        raise ValueError("daily timestamp must be timezone aware")
    started = started.astimezone(UTC)
    if sandbox_root is None and acquisition_started_at is not None:
        raise ValueError("production timestamp cannot be overridden")
    if Path.cwd().resolve() != repo:
        raise ValueError("daily job must run from the verified checkout")
    job = work / (started.strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid4().hex[:8])
    job.mkdir(parents=True, exist_ok=False)
    raw.mkdir(parents=True, exist_ok=True)
    # Lock covers both private branches, shared RAW and CURRENT pointer.
    with RolloverLock(raw / ".daily-writer-lock"):
        prior = latest_current(ranking)
        backend = PersistentLocalRawStore(raw)
        if seed_run:
            _seed(raw, backup, backend, seed_run)
        elif prior and not (raw / "acquisition").exists():
            _seed(raw, backup, backend, prior[1]["raw_run_id"],
                  expected=prior[1]["evidence"])
        cfg = _load_config(repo / "config/tcg.yaml")
        if not cfg.get("publication", {}).get("onedrive", {}).get("enabled"):
            raise ValueError("private publication disabled by profile")
        catalog = repo / _api_config(cfg)["release_catalog"]
        # Stage against the accepted catalog first. No canonical bundle or
        # pointer exists until the independent boundary check succeeds.
        _validate_transition(prior, catalog, started)
        known_stage = run_current(repo=repo, job=job / "current", raw=raw,
            backup=backup, ranking=ranking, catalog=catalog, started=started,
            defer_publication=True, client=client)
        (job / "known-stage.json").write_text(json.dumps(known_stage, indent=2, ensure_ascii=False), encoding="utf-8")
        observer = {"status":"VERIFIED", "mode":"fixture" if sandbox_root is not None else "daily"}
        try:
            if sandbox_root is None:
                import contextlib
                from official_release_observer.__main__ import main as observe
                path = job / "official-observer.json"
                t_observer = time.perf_counter()
                with path.open("x", encoding="utf-8") as out:
                    with contextlib.redirect_stdout(out):
                        rc = observe(["--network", "--save", "--daily-check"])
                observation = json.loads(path.read_text(encoding="utf-8"))
                from official_release_observer.parsing import stable, sha as observer_sha
                review_digest = observer_sha(stable(observation))
                coverage = observation["coverage"]
                observer.update(report_sha256=sha(path), review_digest=review_digest, complete=coverage["complete"],
                    coverage_errors=coverage["coverage_errors"],
                    http_requests=coverage.get("http_requests"),
                    discovered_count=coverage.get("discovered_count"),
                    skipped_unchanged_non_events=len(coverage.get("skipped_unchanged_non_events", [])),
                    excluded_known_nonmembers=coverage.get("excluded_known_nonmembers", []),
                    elapsed_seconds=time.perf_counter()-t_observer)
                if rc != 0:
                    raise ProvisionalGateError("official discovery incomplete; prior reference retained")
                observer_report = None
            selected_catalog, provisional = _catalog_for_current(repo, job, catalog, started,
                                                                   observer_report, cards_html,
                                                                   sandbox_root is None)
        except (ValueError, OSError) as exc:
            # Unknown or degraded authority can never permit canonical visibility.
            observer.update(status="HOLD", reason=str(exc))
            report = {"completed":{"action":"HOLD_OBSERVER"},
                      "current":{"action":"HOLD_OBSERVER", "staged":known_stage},
                      "observer":observer, "started":_stamp(started)}
            (job / "daily-report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            return report
        if provisional:
            # Re-select each half-open scope using canonical RF1. The shared
            # provisional pool reuses verified stable snapshots; recent and
            # conservative tournaments still obey the existing refresh policy.
            p = job / "provisional-evidence"
            provisional_raw = work / "provisional-raw"
            _safe_path(provisional_raw)
            provisional_raw.mkdir(parents=True, exist_ok=True)
            rid = known_stage["run_id"]
            e = known_stage["evidence"]
            archive_path = backup / (rid + ".zip")
            if sha(archive_path) != e["backup_sha256"]:
                raise ValueError("known observation backup changed")
            archive = verify_archive(archive_path, backend, rid)
            restored = restore_canonical_raw_run(provisional_raw / "acquisition", rid, archive)
            if restored.source_manifest_sha256 != e["raw_manifest_sha256"]:
                raise ValueError("rollover seed provenance mismatch")
            finalized = run_current(repo=repo, job=job / "provisional-completed", raw=provisional_raw,
                backup=p / "backup", ranking=ranking, catalog=selected_catalog,
                started=started, provisional=True, scope_mode="latest_completed", client=client)
            completed = {"action":"HOLD_PROVISIONAL_BOUNDARY", "candidate":finalized}
            current = run_current(repo=repo, job=job / "provisional-current", raw=provisional_raw,
                backup=p / "backup", ranking=ranking, catalog=selected_catalog,
                started=started, provisional=True, client=client)
            observer["status"] = "NEW_BOUNDARY_PROVISIONAL"
        else:
            if Path(selected_catalog).resolve() != Path(catalog).resolve():
                raise ValueError("nonprovisional catalog substitution")
            completed = run_job(repo_root=repo, work_root=job / "completed",
                acquisition_started_at=started, publish_private=True,
                private_raw_root=raw, private_backup_root=backup, private_ranking_root=ranking,
                private_client=client)
            current = _publish_staged(repo=repo, job=job / "current", raw=raw, backup=backup,
                ranking=ranking, catalog=catalog, staged=known_stage, observer=observer)
            # Waiting for data is allowed only until this release has its first ranking.
            released = resolve_release(load_release_catalog_snapshot(catalog), mode="auto",
                                       acquisition_started_at=started)
            if (prior and prior[1]["window"]["code"] == released.code
                    and current["action"] in {"NO_ELIGIBLE_DATA", "INSUFFICIENT_RANKING_DATA"}):
                current = {"action":"HOLD_CURRENT_DATA", "staged":current}
        report = {"completed":completed, "current":current, "observer":observer,
                  "known_observation":known_stage, "started":_stamp(started)}
        (job / "daily-report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return report


def exit_code(report):
    held = (report.get("observer", {}).get("status") == "HOLD"
            or report.get("current", {}).get("action") == "HOLD_CURRENT_DATA")
    return 1 if held else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--work-root", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sandbox-root", type=Path)
    mode.add_argument("--publish-private", action="store_true")
    parser.add_argument("--seed-run")
    parser.add_argument("--observer-report", type=Path)
    parser.add_argument("--cards-html", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = run_daily(repo_root=args.repo_root, work_root=args.work_root,
                       sandbox_root=args.sandbox_root, seed_run=args.seed_run,
                       observer_report=args.observer_report, cards_html=args.cards_html)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())
