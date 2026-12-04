# POCKET-BACKUP-01 / isolated candidate (G1 + G2)

Authority: Andrea. G1 [GO](https://github.com/indren9/ptcgp_ranking/issues/38#issuecomment-7414012255); G2 [GO](https://github.com/indren9/ptcgp_ranking/issues/38#issuecomment-7414822091).
Base main: 76d4d8f05a244b2bf5b2dd0410f547e9fdf4252c.
Installed Pocket revision remains da5a649fd7beaba02c172488ddfc4edebab22a62.
G1 patch preserved separately: SHA256 18bf9662c0878aa909cecb8e45d5952caf6df6ba8bfbadaa2e0d270337319c2b.

## Contract and boundary

- Dedicated Pocket adapter reuses canonical local validation, content-addressed persistence, TCG immutable local store and exclusive ZIP primitives. TCG code unchanged. No permanent second local RAW copy.
- Opt-in only: private Pocket canonical LIVE acquisition, before acquisition CSV/Core, with three explicit absolute disjoint roots. Not enabled by default, not wired to launcher/scheduler, no shadow/legacy/offline/TCG/public activation.
- Original run identity, canonical manifest, reference hashes, metadata binding, raw_refs and LIVE diagnostics validated before archival. Invalid original RAW blocks new downstream output; no fallback. Archive I/O, existing archive conflict, incomplete ZIP and receipt failure are independent of scientifically valid ranking.
- ZIP retains original run_id; byte-identical verified reuse; collision/partial archive HOLD, no overwrite. Restore only to a new isolated root outside OneDrive; no latest pointers. Distinct paths may share the same content-addressed object only when size and hash agree; duplicate relative paths, duplicate members, conflicting mappings, missing/unexpected entries rejected. ZIP SHA, CRC, inventory and canonical readback verified.
- F01: original revision comes from software.git_revision. A supplied hash or matching catalog version is not proof of effective scientific profile or catalog content. Full ranking readiness stays HOLD absent independent original evidence.
- F02: shared-blob index handling corrected; actual fixtures exercise round-trip, corruption, conflicts and retries.
- Independent readback classification is pure, not wired to live or any cloud provider. No authenticated readback means CLOUD_PENDING. Authenticated size/QuickXor mismatch or downloaded SHA mismatch means CLOUD_ERROR. Metadata match alone remains pending for independent content proof. Only authenticated matching metadata AND independently downloaded SHA match can be classified CLOUD_PASS. No credentials, uploads or new jobs.

| Condition | Ranking | Independent status |
|---|---|---|
| Invalid canonical RAW | BLOCK prior to Core | RAW_INTEGRITY_FAIL 40 |
| Locally verified ZIP | subject to existing QA | CLOUD_PENDING 30 |
| Existing conflict or incomplete ZIP / unavailable destination | subject to existing QA | ARCHIVE_HOLD 21 |
| ZIP/receipt I/O | subject to existing QA | ARCHIVE_ERROR 22; receipt or explicit log fallback |
| Cloud error | subject to existing QA | CLOUD_ERROR 31 (readback classification only) |

Receipts are immutable local records. Retry only exact original run_id with no new acquisition. Ranking process exit remains separate from backup status. G4 must implement/authorize actual activation and independent readback/reconciliation (no automatic retention job).

## Historical lineage and recovery

Eight original manifests: first four (25 Nov twice, 26, 27) d39c7eca97c8e0eb85fda770085f77fb4a13674b; 28 Nov 139bf16d930861f5b7ef5a0efd371e817633ff95 (local-only Git commit); 1/3/4 Dec da5a649fd7beaba02c172488ddfc4edebab22a62. Launcher logs corroborate exact revisions and profile path. Git blob for versioned Pocket YAML is 3a738663a618d6353a02c0a92fe64fdd08e5e524 on first revision and 008e76384c5ab123123282420048aacc1fc61a16 on both later revisions. Release catalog blob ecd2f310a4fadf7863c1b244598e80261a92fdd0 (v4) common to all. QR reference blob ee6f53ad7b091d1d115ac51aeffe14451d123da7 on both later revisions; absent on first revision. These versioned artifacts are not proof of the complete original effective profile. Latest ranking manifest has a partial config_summary, not complete configuration hash. Full ranking reproduction remains HOLD; acquisition replay is a distinct proof.

Sandbox recovery uses original manifest scope, original acquisition_started_at, selection, raw refs and eligibility, original source revision, offline mode with network socket operations blocked. No relabelling of source provenance. Separate replay ID under isolated restored root. No current scope resolution, no production outputs touched.

Seven post-stable runs contain 2,438 refs; eight including first mirror reconciliation contain 2,749 refs. No date-only dedup. Reinventory at actual authorized G4 cutover. Historical mirror and R2 remain KEEP.

## Configuration and retention (G4 proposal only)

- Initially retain all verified archives; review actual storage after use. No pruning or deletion; preserve FROZEN, milestone, incident and baseline evidence.
- Minimal separately authorized package: launcher + two repo pointers, sanitized task XML (triggers/mutex/sleep), exact deployed revision and dependency versions, run-specific effective profile hash, catalog/QR reference hashes, publication profile, content hashes and restore instructions. No secrets, caches, virtual environment or permanent duplicate RAW.
- Protect local-only 28 Nov revision using a minimal recoverable Git bundle with an isolated ref, verified bundle and clone/readback in G4. G2 historical source snapshots are sandbox replay inputs, not deployed backup or a complete Git recovery package. Never push the historical branch.
- G4 actual cloud verification: independently authenticated metadata (size and QuickXor); distinguish metadata evidence from independently downloaded ZIP SHA256. No unattended auth means pending, reconcile later under separate authority.

## Gates

G2 correction, isolated QA, sandbox backfill/restore/replay; draft PR and relevant CI only after local QA. G3 review/merge, G4 cloud/config package/deployment, G5 ordinary productive run remain STOP. No launcher, scheduler, watcher, TCG, R2, FROZEN, mirror, QR, methodology, scientific YAML or production writes.

## G2 measured evidence

Final targeted candidate suite: 117 passed, 18 deprecation warnings, exit 0. Eight original sources validated including metadata binding; 2,749 references. The 25 Nov 08:15:33 run matches historical mirror by required paths and file hashes; idempotent archive retry verified. Actual per-run evidence is recorded in G2_RESULTS.json in the isolated sandbox, not committed to Git. Final batch: 8/8 archive, exact file restore and historical acquisition replay PASS (exit 0; zero new API calls). Final verification using corrected validator: 8/8 ZIP SHA/CRC/inventory, canonical metadata, original and restored file hash comparison and replay evidence PASS (exit 0). Production HEAD and clean status, launcher and two repo pointer hashes unchanged. Eight ZIPs total 20,903,582 bytes versus 179,270,361 source bytes; seven arrears 18,511,640 bytes versus 158,734,948 bytes. At 365 runs/year mean 965,249,800 bytes; +50% margin 1,447,874,700 bytes. Full historical ranking remains HOLD due to missing effective configuration proof. Cloud verification NOT_ATTEMPTED. G2_FINAL_VERIFICATION.json contains exact per-run IDs, hashes, sizes and checks, held outside Git. Draft PR only; no merge or deployment.

CI #47363534703 on initial draft head 95be9e6ff5496b22cbfe6cb1aa50bb1189d1337f: 1,241 passed, 1 failed, 36 warnings. Existing test_cli_run_passes_options_to_pipeline detected extra private_pocket_backup=None on non-opt-in CLI path. Minimal correction: omit the kwarg unless explicit opt-in; existing tests unchanged. Local targeted suite including the six existing CLI tests: 123 passed, 18 warnings, exit 0. Archive/replay implementation and previously verified real-data evidence unchanged. Full CI on corrected head required before G3.

## G3 — bounded provenance and JSON shape correction (2026-12-04)

Authority: [G3 GO](https://github.com/indren9/ptcgp_ranking/issues/38#issuecomment-7416237948). G2 reviewed head 078cff6a2a551c53c41990d1b538916c1b6dd53d; CI 47364283079 passed 1,242 tests. The earlier G2 STOP is historical; only the two corrective deltas, required QA/CI, review and conditional merge are authorized. G4/G5 remain STOP.

Future opt-in private Pocket LIVE:
- Observe the resolved in-memory profile after AUTO pinning, before actual canonical acquisition scope resolution and Core. Expand the MARSConfig defaults (including SEED), resolved Core defaults using existing conversion helpers, stage switches, acquisition settings, relevant selected YAML fields, publication profile, report alias policy and QR identity. Actual original source/scope/eligibility/start and revision are bound from validated acquisition manifest. No secret fields, operational endpoints or absolute host paths are copied into configuration evidence.
- Record Python and relevant dependency versions, actual reference SHA-256, exact Git revision/path/blob SHA-256 and verified checkout transform. IDENTITY and exact reversible LF_TO_CRLF are supported; unbound content, missing dependencies, dirty tree, revision mismatch, unsupported scientific settings and prior-stage inputs are explicit limitations. These observations are not an installed environment lock or a certification of full ranking replay.
- Write immutable local `receipts/<run_id>/effective-config-v1.json` before archive I/O. It includes canonical effective configuration content, hash, input observation hash, run ID and original manifest SHA-256. After independently verified RAW ZIP, write sibling `<run_id>.config-v1.json` with its exact ZIP SHA-256 and the binding. Exclusive write/readback or byte-identical reuse; conflict is HOLD, never overwrite. Archive-only retry reuses original local evidence, without acquisition or current-profile substitution. No configuration retrofitting to the eight historical ZIPs.
- Ranking manifest links receipt ID and SHA-256, source/ZIP identity, configuration sidecar identity/hash and final runtime observation MATCH/DRIFT/NOT_VERIFIED only on the opt-in route. Existing RAW/receipt/cloud statuses refer to RAW; `config_evidence` reports independent status, sidecar status and cloud status. A verified RAW ZIP with failed configuration packaging does not certify the complete package. Capture is pre-Core and survives downstream failure; final observation detects persistent changes in effective settings/reference identities. Data-derived parameters remain governed by the unchanged scientific code and inputs. No claim of full ranking replay, even when observations match.
- Narrow original JSON object/array/scalar/nested-shape checks, rejecting duplicate keys/non-standard constants; malformed original manifest, metadata, raw_refs or diagnostics raises RAW_INTEGRITY_FAIL before Core and emits receipt where possible. No blanket AttributeError catch. Prior valid outputs protected; configuration or archive packaging error independent of scientifically valid ranking.
- G4 restore verification: independently verify downloaded ZIP hash and CRC/inventory, restore fresh root using G2 helper, independently verify sidecar bytes against recorded SHA, call `verify_sidecar` with restored source-manifest hash and independently verified ZIP hash; reconstruct tracked dependency bytes via `recover_reference` and check SHA-256. Preserve local binding/receipt and sidecar, distinguish RAW cloud metadata+content proof from sidecar/package cloud proof. Raw-only CLOUD_PASS is not package success.
- G4 plan: reinventory cutover RAW IDs; reconcile first 25 Nov mirror and reuse eight G2 ZIPs without relabeling historical lineage. Independently compare remote size/QuickXor and downloaded SHA-256 for each ZIP, new sidecars and minimal config package. Retain all initially (0.965 GB/year measured, +50% 1.448 GB); no pruning. Verified Git bundle/clone readback for local-only 28 Nov commit 139bf16d930861f5b7ef5a0efd371e817633ff95, sanitized launcher/pointers/task XML, exact deploy revision and dependencies; no secrets. Deploy via separately approved opt-in with rollback to prior launcher/revision; no scheduler/watcher changes without mandate. G5 ordinary productive run separately gated.
