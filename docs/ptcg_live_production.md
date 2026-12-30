# Pokémon TCG Live production acquisition

## Status

This document records the frozen production contract for the Pokémon TCG
branch of PTCGP Ranking / MARS.

The canonical target is **Pokémon TCG Live Standard**, not physical Standard.

Pokémon TCG Live is a fully supported production target: Tournament API
acquisition, TCG Live Standard eligibility, latest-completed window selection,
Core, MARS, reporting, canonical raw persistence, and exact OFFLINE replay are
all part of the supported software contract.

The repository also keeps a public TCG Live demonstration snapshot. That public
example is intentionally refreshable but is not a continuously updated service
and carries no freshness SLA.

## P2 local private operation — 2026-11-27

**Owner accepted / P2 CLOSED (local deployment).** This dated addendum records the P2 extension; the original frozen contract, historical run results and hashes below are preserved as history. In particular the September CRI boundaries and public demonstration state below are not the current local private catalog or ranking.

- The operative catalog for P2 is `data/reference/ptcg_live_windows.json`, version `tcgl-expansion-boundaries-2026-11-07-issue36-c4-post-dlr-branch-v1`, Git blob `1e3ccbe003355a5a778fcf41582ec435cfc33768` from PR #37 Gate C.4. The original candidate_provenance records its preparation-time authority and is retained byte-for-byte; later local deployment is authorized in the P2 WBS, not by editing that historical metadata.
- Approved half-open windows (UTC): CRI [2026-05-21 17:00, 2026-07-16 17:00); PBL [2026-07-16 17:00, 2026-09-15 17:00); 30C [2026-09-15 17:00, 2026-11-05 17:00); DLR [2026-11-05 17:00, open). At the WP4 exercise, 30C is latest-completed and DLR is CURRENT.
- The local private controller runs daily at 10:15 via the common launcher, with the global mutex and TCG sleep protection. Its explicit `--publish-private` path is independent of the public GitHub state and mutually exclusive with public flags.
- The private plan compares complete window identity (code/name/start/end/catalog version). A verified matching private completed set yields NOOP, with zero acquisition and no publication. A new completed window requires the canonical acquisition, persistent RAW, restore and exact OFFLINE replay checks before publication.
- Private layout: `OneDrive/Giochi/Pokemon/TCG/Ranking/standard/<CODE>__<SANITIZED_NAME>/`; files `rankings/mars/mars_ranking_latest.csv`, `matrices/heatmaps/wr_heatmap_latest.png`, `run/run_manifest_latest.json`. The consumer `latest_completed()` verifies directory identity, manifest, output hashes and latest UTC end; no duplicate mutable latest pointer. The publisher stages then renames one directory on the local filesystem; cloud synchronization is not atomic.
- RAW persistence: see [local RAW contract](tcg-private-local-raw-contract.md). The persistent primary is outside the checkout/cache and the backup is a private OneDrive ZIP per run; S3 compatibility remains for other paths. No automatic fallback from S3.
- TEMP CURRENT / identity binding and earlier guarded flat-layout helpers remain candidate or historical paths, not the daily private completed-set job. CURRENT DLR replay in WP3 used a temporary wrapper; native TEMP/binding and future real rollover are not certified by the G6 NOOP.
- Public TCG demonstration and prior artifacts retain their independent state; no automatic public refresh or migration of historical generations. Pocket, canonical Tournament API, effective YAML, Core/MARS methodology and FROZEN remain unchanged.

Authority, deployed source revisions, QA and evidence: [P2 WBS](https://app.notion.com/p/4230b32ce547811983cafed6a7286d13) and [RAW contract](tcg-private-local-raw-contract.md). This review branch is not itself an authorization for remote integration.

## TCG-DAILY-CURRENT-01 candidate addendum — 2026-12-01

Authority: [implementation GO](https://github.com/indren9/ptcgp_ranking/issues/38#issuecomment-7308282796).
Candidate only: separate owner review, merge and activation gates remain.
The earlier P2 and frozen statements below are historical evidence, not rewritten.

- The new private daily entrypoint is `python -m scripts.tcg_live_daily`.
  It retains COMPLETED planning, finalization and verified NOOP but always
  proceeds to an independent CURRENT acquisition when the canonical boundary
  is known. Every successful daily observation gets a distinct RAW run and
  private generation, even when ranking bytes are unchanged.
- CURRENT uses the existing Tournament API, PTCGL eligibility, RF1 72-hour
  stable RAW policy, 4-second pacing, exact replay from independently verified
  backup and existing bundle reconciliation. The original acquisition scope
  is pinned from the validated RAW manifest for explicit TCG replay.
- Reads are incremental (Pocket and TCG): data already acquired and settled
  (past the 72-hour horizon) is not requested again. The listing ends one whole
  page before the scope start when the responses prove newest-first order;
  details observed after the horizon stay in
  `tournaments/<id>/settled_details.json`, also across an interrupted run. They
  are judged again by the current scope and criteria and read anew if the
  listing changes; a snapshot built from them carries their observation time.
- The paged listing can skip rows. A saved tournament of the window that is
  missing from it is requested by id: only "Tournament not found" drops it, any
  other failure keeps the saved raw (`unlisted_kept`, `unlisted_removed`).
- A tournament becomes final only when its raw was read at least 72 hours after
  its start. Raw read earlier is read once more (details, standings, pairings),
  saved tournament by tournament so an interrupted run resumes. A failed or
  empty answer keeps the stored raw and is retried next run. The read time is
  kept in `tournaments/<id>/observed.json`, because snapshot metadata keeps the
  first save also when a later read finds the same content.
- CURRENT private consumer: `Ranking/current/standard/latest.json` points
  to a hash-verified immutable generation in
  `Ranking/current/standard/<CODE>__<NAME>/runs/<RAW_RUN_ID>/`.
  The ranking, heatmap and manifest keep the P2 relative file names.
  COMPLETED remains under `Ranking/standard/` and never accepts CURRENT.
  Pointer replacement is local atomic visibility, not cloud sync atomicity.
- The existing official observer and R3 stage/binding gate are reused.
  Private production requests a fresh bounded official review; only an
  effective verified new event triggers one bounded Limitless card-catalog
  reference GET and exact name/code binding (not tournament HTML acquisition).
  Unknown/conflicting or incomplete temporal evidence fails closed; absent or
  ambiguous identity mapping retains TEMP. A verified TEMP or bound staging
  catalog is candidate-only: no canonical promotion or COMPLETED publication
  from it. Canonical rollover finalizes the previous scope before publishing
  the next CURRENT; a missed boundary is held.
- See the [RAW contract](tcg-private-local-raw-contract.md) for shared private
  persistence and recovery. Public and Pocket entrypoints/flags remain unchanged.
- After independent review and separate activation approval only: preserve the
  existing dedicated checkout, common launcher/mutex, sleep protection and
  10:15 task; change only the TCG module to `scripts.tcg_live_daily` with
  `--publish-private`, existing work/report arguments, and no public flags.
  Before the first exercise, import an explicitly approved compatible DLR
  RAW run into the existing local object store and verified ZIP backup; seed
  the new acquisition pool only if absent, never relabel the archived scope.
  First exercise must verify both branches and actual private readback.
  Rollback restores the prior dedicated checkout and completed-only entrypoint;
  never delete valid CURRENT generations, RAW, ZIPs or completed history.

## Canonical acquisition source

- Provider: Limitless
- Source: Tournament API
- Game: `PTCG`
- Format: `STANDARD`
- Channel: online only
- Platform: `PTCGL`
- Public tournaments only
- Decklists required

Legacy HTML is not the canonical production source for this target.

## Eligibility policy

Production policy:

`ptcg_live_standard_v1`

A tournament is eligible only when all required conditions are explicitly
supported by the API record.

In particular:

- `isOnline = true`
- `platform = PTCGL`

If platform is required but absent, the record is classified as
`invalid_record` and excluded fail-closed.

The pipeline must not infer PTCGL merely from `isOnline = true`.

## Window policy

Production uses `latest_completed`.

TCG Live v1 boundaries are:

1. official full-expansion availability on Pokémon TCG Live;
2. official Pokémon TCG Live Standard rotation.

Early availability of individual cards is not a v1 boundary. It may become a
future diagnostic/refinement but does not split production windows in v1.

The dedicated catalog is:

`data/reference/ptcg_live_windows.json`

The catalog currently freezes the boundary required for the first production
window:

- Chaos Rising: `2026-05-21T00:00:00Z`
- Pitch Black: `2026-07-16T00:00:00Z`

Therefore, at the 2026-09-05 integration gate, the latest completed window is:

`[2026-05-21T00:00:00Z, 2026-07-16T00:00:00Z)`

with code `CRI`.

The JSON keeps `boundary_kind` metadata so later catalog updates can represent
both expansion-availability and Standard-rotation boundaries. Runtime reuses
the existing release-chain contract for backward compatibility.

## T4 real shadow validation

Frozen run:

`ptcgl-shadow-cri-20260905T150853Z`

Results:

- selected tournaments: 470
- participants: 31,286
- classified participants: 31,280
- unclassified participants: 6
- classification coverage: 99.9808%
- comparable matches: 67,028
- acquisition failures: 0

Selection exclusions:

- wrong format: 89
- wrong platform: 35
- decklists disabled: 20
- invalid record: 178

All 178 invalid records had missing platform.

- 172 were offline;
- 6 were online with platform absent.

Those 6 remain excluded fail-closed because the source does not prove they
were PTCGL events.

## T4 replay reproducibility

OFFLINE replay passed with zero network access.

The replay reproduced exactly:

- selected tournament IDs;
- classification totals;
- comparable-match total;
- public contract hashes.

Frozen contract hashes:

- `top_meta_decklist`:
  `e87d5975fdf321387264be1a0fe63341c143aa2051cbc3b227f5ccf82947691b`
- `matchup_raw`:
  `3778cb24e1ff19e0e10403b212b420847356ba5f3b8e369d8df47a5bc3b8a3bb`
- `dense_score`:
  `00553e14c9b69ef732d1967c599676ed0dc60ae559604bbd0321f84b391b3aa1`

T4 status:

`PASS / CLOSED / FROZEN`

## HTTP operational policy

Tournament API production uses:

- HTTP cache TTL: 0
- minimum request interval: 4.0 seconds
- discovery page size: 50
- discovery maximum pages: 100
- raw stable-snapshot reuse: enabled under the existing RF1 rules

The 4-second interval is an operational pacing value validated during T4. It
is not claimed to be an official Limitless quota.

Transport connection errors and timeouts use the existing bounded retry /
exponential-backoff behavior.

## Core and MARS

The acquisition layer changes only the source and scope selection.

Downstream Core contracts remain unchanged:

- `score_latest.csv`
- `filtered_wr_latest.csv`
- `n_dir_latest.csv`

MARS remains source-agnostic.

Frozen MARS lower-bound penalty:

`Z_PENALTY = 1.96`

No TCG-specific MARS retuning is introduced by this integration.

## First Core + MARS production validation

The first full production-path validation used the frozen T4 raw dataset via
OFFLINE replay:

`ptcgl-shadow-cri-20260905T150853Z`

The run exercised:

`Tournament API replay -> production bridge -> Core -> NaN filter -> contracts -> MARS`

Network access was explicitly forbidden during the replay.

Observed acquisition result:

- acquisition source: `tournament_api`
- execution mode: `offline`
- network calls: `0`
- T4 contract hashes: identical to the frozen LIVE run

Core result:

- retained axis: 27 decks
- score rows: 702
- expected cardinality: `27 * 26 = 702`
- WR matrix: `27 x 27`
- n_dir matrix: `27 x 27`
- WR diagonal: NaN
- n_dir diagonal: NaN
- WR directional symmetry maximum error: `0.0`
- no mirror rows: PASS
- `N = W + L + T`: PASS
- unique directional pairs: PASS
- `n_dir = W + L`: PASS
- W/L/T directional symmetry: PASS

`WR_dir` is contractually rounded to two decimal places. Validation against
the unrounded mathematical value can therefore differ by at most 0.005
percentage points. The observed maximum difference was
`0.005000000000002558`; validation against the two-decimal contractual value
had maximum error `0.0`.

MARS result:

- ranking rows: 27
- `K_used = 28.91366458960192`
- all 27 ranked decks used all 26 opponents
- coverage: 100% for every ranked deck

Top three by `Score_%` in this validation run:

1. `dragapult-ex` — 92.640398
2. `crustle-dri` — 92.425948
3. `dragapult-blaziken` — 90.564790

Validation status:

`PASS`

## Current LIVE operational validation

A subsequent production LIVE run was executed with the canonical TCG Live
configuration.

Run:

`limitless-api-live-20260905T213244704558Z`

Result:

- acquisition source: `tournament_api`
- execution mode: `live`
- selected tournaments: 469
- classified participants: 31,256
- unclassified participants: 6
- comparable matches: 66,975
- acquisition failures: 0
- Core retained axis: 27 decks
- score rows: 702 = `27 * 26`
- MARS ranking rows: 27
- minimum coverage: 100%
- `K_used = 28.91366458960192`

The ranking remained materially stable relative to the frozen T4 validation.

### Mutable LIVE source rule

Limitless Tournament API data may change retroactively.

A LIVE run is therefore authoritative for the data exposed by Limitless at
that acquisition timestamp. A later LIVE run is not required to reproduce the
contract hashes of an earlier LIVE run.

Exact reproducibility of a historical run is guaranteed by its frozen raw
snapshots, manifest and OFFLINE replay.

During this validation, T4 selected 470 tournaments and T5 selected 469.
One previously selected tournament disappeared from the fresh Limitless
discovery:

`6a0f640adfbdf089cbbdea7f`

The removed tournament accounted exactly for:

- 24 fewer participants
- 24 fewer classified participants
- 55 fewer pairings
- 53 fewer comparable matches

The fresh discovery catalogs also showed broader retroactive mutation:
6 tournament IDs disappeared and 5 appeared between T4 and T5, including
records with historical dates.

This behavior is treated as upstream source mutability, not as a production
pipeline failure.

### Runtime note

The observed wall-clock duration of approximately 11.5 hours is not treated
as a production runtime benchmark. The run spanned an overnight system
suspension interval. Raw fetch timestamps and rate-limit observations show
that the process resumed and completed successfully after wake.

Validation status:

`PASS`

## Latest-completed planning and public demonstration

TCG Live uses dedicated latest-completed planning and publication tooling. The
existing Pocket automatic latest-completed workflow remains unchanged.

The TCG Live tooling uses:

- catalog: `data/reference/ptcg_live_windows.json`
- state: `.github/tcg-live-latest-completed-meta-state.json`
- public demonstration target: `public/tcg-live/latest-meta/`

The controller resolves `latest_completed` from the official TCG Live boundary
catalog.

Decision contract:

- if the resolved completed window matches the published state: `noop`
- if the resolved completed window changes: `publish_required`

The current frozen publication state is CRI
`[2026-05-21, 2026-07-16)`, the window that passed LIVE, OFFLINE, Core and MARS
production validation.

This planner/job/publisher infrastructure is supported and retained. The frozen
product contract does **not** require a scheduled TCG Live GitHub Actions
workflow, automatic refresh at every boundary, continuous public freshness, or
a freshness SLA. Publication is an intentional operation performed when a new
public demonstration snapshot is wanted.

## TCG Live candidate transaction

The dedicated TCG Live publication transaction preserves two safety stages:

`LIVE acquisition -> canonical raw persistence -> raw restore -> exact OFFLINE replay -> Core -> MARS`

must complete successfully before public packaging is allowed. The OFFLINE
replay must use zero network calls and reproduce the canonical LIVE acquisition
evidence exactly.

Public bundle generation and atomic publication remain a separate guarded step.
A candidate run can therefore complete without modifying public files or TCG
Live publication state.

### T6B1 real candidate validation

The complete TCG Live candidate transaction was validated with a real LIVE
acquisition while publication remained disabled.

Canonical LIVE run:

`limitless-api-live-20260906T141630666726Z`

Validated path:

`LIVE -> canonical raw persistence -> raw restore -> exact OFFLINE replay -> Core -> MARS`

Observed result:

- candidate status: `candidate_ready`
- latest completed window: CRI `[2026-05-21, 2026-07-16)`
- OFFLINE network calls: `0`
- MARS ranking rows: `27`
- public publication performed: `false`

The restored OFFLINE replay passed the exact acquisition-evidence
reconciliation against the canonical LIVE run.

T6B1 validation status:

`PASS`

## TCG Live public bundle and atomic publication

T6B2 generalizes the existing latest-completed bundle producer without
changing its Pocket defaults.

The same producer can now explicitly package TCG Live with:

- game code: `PTCG`
- display game: `Pokémon TCG Live`
- public prefix: `public/tcg-live/latest-meta`

TCG Live publication is isolated from Pocket and writes only:

- `public/tcg-live/latest-meta/ranking.csv`
- `public/tcg-live/latest-meta/heatmap.png`
- `public/tcg-live/latest-meta/manifest.json`
- `.github/tcg-live-latest-completed-meta-state.json`

Publication is rollback-safe across the three public files and the dedicated
TCG Live state.

The production job remains non-publishing by default. CLI publication
requires both `--publish` and `--allow-public-write`.

No scheduled TCG Live publication workflow is required by the frozen product
contract. The planner, job and publisher remain supported tools for intentional
snapshot refreshes.

## Update rule

When a new official TCG Live expansion or Standard rotation becomes a
production boundary:

1. verify the official TCG Live date;
2. append/update the dedicated boundary catalog;
3. preserve the half-open chain;
4. run tests;
5. validate the new latest-completed scope;
6. only then allow production rollover.

Do not derive a TCG Live date from a physical release-date offset.

### Release catalogued before its launch

An approved successor may be added to the catalog before its official date.
Until then the previous window stays open: the daily job keeps publishing it as
CURRENT and the completed set does not change. At the official time the same
job switches to the new release, without another catalog edit.

While the new release has no rankable data yet, the job waits and exits with 0.
Once a CURRENT ranking of a release has been published, missing or insufficient
data for that same release is a failure (`HOLD_CURRENT_DATA`, exit code 1) and
the published ranking is kept.

A new `catalog_version` alone does not break the private lineage: CURRENT is
still identified by code, name and start, and a completed set by code, name,
start and end. Any change to those values still stops for review.

Add the official announcement to `candidate_provenance.evidence` together with
the entry, so the daily observer can report a later change of date.

After validation, refreshing `public/tcg-live/latest-meta/` is an intentional
product decision, not an automatic service obligation.


## TCG-DAILY-ORCHESTRATION-01 — candidate (2026-12-01)

Authority: [approved correction](https://github.com/indren9/ptcgp_ranking/issues/38#issuecomment-7313693464).
The G3 production exercise on PR #49 stopped before acquisition because the
generic landing-page crawl admitted a global rules banner. Production was
rolled back; this candidate does not authorize another deployment.

- Freeze one UTC observation time and use the accepted catalog. Acquire,
  persist/backup, restore and replay the known scope before checking release
  evidence. The result is a staged observation, not a CURRENT/COMPLETED bundle.
- The daily observer uses fresh category RSS, scoped category landing and
  advertised category sitemap. Legacy off-category observations remain immutable
  but are not rechecked as category members when their sealed category differs
  and no fresh or historical category membership exists. Missing genuine
  members, relevant authority failures and unresolved scope evidence hold.
- After a complete baseline with the daily policy, the fresh sitemap revision
  token may avoid re-reading only a previously verified explicit non-expansion
  event with unchanged URL, token, identity and parser/authority versions and
  no RSS signal. New, changed, ambiguous, exact-release and missing-token
  evidence is re-read. No arbitrary age/TTL grants permission to skip; an
  incomplete baseline triggers full bounded reconciliation. Provider lastmod
  is a revision signal, never proof of a release boundary.
- Current-scope conflicts hold. Sealed conflicts demonstrably before the
  earliest accepted catalog window (dated event, publication and any edit
  evidence all outside that window) remain unresolved historical evidence, not
  new expansion candidates. Accepted mapped source timestamps must match the
  catalog. Unknown or superseded observer evidence never advances visibility.
- After verified no new boundary, the protected completed route runs and the
  staged CURRENT is reconciled by the existing producer and promoted with
  observer receipt and source/input hashes. On observer failure retain the RAW,
  backup, staged ranking/replay and explicit HOLD report; return nonzero from
  the CLI; preserve prior CURRENT and COMPLETED pointers.
- If a new official boundary is verified but the catalog is not canonically
  approved, keep the old/new results isolated in R3 TEMP/BOUND staging. Restore
  the known observation's verified archive into the candidate pool and
  independently select/replay the closed and open half-open scopes with distinct
  manifests. RF1 still mandates fresh discovery per LIVE scope and refresh of
  recent/conservative snapshots; stable compatible payloads are reused. No
  relabeling, no canonical finalization/promotion before owner approval.
- With a genuinely approved new catalog, the existing canonical COMPLETED
  finalizer and private CURRENT publisher preserve the prior lineage. All
  publication checks and rollback protections remain operative. No changes to
  Pocket, public workflows, scheduler, methodology, effective science config or
  FROZEN.
