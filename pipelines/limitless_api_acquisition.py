from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
import json
import logging
import os
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any, Callable, Iterable, Mapping

import pandas as pd

from acquisition.aggregation import (
    MatchAggregationResult,
    MetaAggregationResult,
    aggregate_matchups,
    aggregate_meta,
)
from acquisition.contracts import (
    AcquisitionContracts,
    AcquisitionFrames,
    RawPayloadRef,
    adapt_matchup_raw,
    adapt_top_meta_decklist,
    build_acquisition_contracts,
    hash_dataframe,
    materialize_dense_score,
)
from acquisition.manifest import (
    AcquisitionManifest,
    AggregationSummary,
    NormalizedSummary,
    RawSummary,
    validate_manifest_dict,
)
from acquisition.scope import EligibilityPolicy, ScopePolicy
from acquisition.selection import TournamentSelection, select_tournaments
from domain.releases import ReleaseCatalog, require_utc
from sources.limitless.tournament_api.client import LimitlessTournamentApiClient
from sources.limitless.tournament_api.normalize import (
    PAIRING_COLUMNS,
    PARTICIPANT_COLUMNS,
    TOURNAMENT_COLUMNS,
    normalize_snapshot,
)
from sources.limitless.tournament_api.raw_store import (
    ImmutableRawStore,
    PAYLOAD_TYPES,
    TournamentRawSnapshot,
    sha256_json,
)
from sources.limitless.tournament_api.release_catalog import (
    load_release_catalog_snapshot,
    parse_utc_datetime,
    resolve_release,
    scope_for_release,
)
from storage.acquisition import FileJsonCache

DEFAULT_RELEASE_CATALOG = Path("data/reference/pocket_releases.json")
SOURCE_NAME = "Limitless Tournament API"
SCHEMA_VERSION = "1"
STABILITY_HORIZON_HOURS = 72.0

log = logging.getLogger("ptcgp")


class AcquisitionPipelineError(RuntimeError):
    pass


class DiscoveryWindowIncompleteError(AcquisitionPipelineError):
    pass


@dataclass(frozen=True)
class AcquisitionRunResult:
    contracts: AcquisitionContracts
    manifest: AcquisitionManifest
    diagnostics: Mapping[str, Any]
    frames: AcquisitionFrames


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)
    return path


def _git_revision() -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
        value = completed.stdout.strip()
        return value or "UNKNOWN"
    except (OSError, subprocess.CalledProcessError):
        return "UNKNOWN"


def _coerce_catalog(value: ReleaseCatalog | str | Path | None) -> ReleaseCatalog:
    if isinstance(value, ReleaseCatalog):
        return value
    return load_release_catalog_snapshot(value or DEFAULT_RELEASE_CATALOG)


def _catalog_payload(catalog: ReleaseCatalog) -> dict[str, Any]:
    return {
        "catalog_version": catalog.catalog_version,
        "source": catalog.source,
        "releases": [
            {
                "code": release.code,
                "name": release.name,
                "release_datetime": release.release_datetime.isoformat().replace("+00:00", "Z"),
                "next_release_datetime": (
                    None
                    if release.next_release_datetime is None
                    else release.next_release_datetime.isoformat().replace("+00:00", "Z")
                ),
                "is_current": release.is_current,
                "source": release.source,
                "catalog_version": release.catalog_version,
            }
            for release in catalog.releases
        ],
    }


def _canonical_discovery_records(records: Iterable[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    seen: dict[str, str] = {}
    out: list[dict[str, Any]] = []
    duplicate_count = 0
    for raw in records:
        if not isinstance(raw, Mapping):
            raise TypeError("tournament discovery rows must be JSON objects")
        row = dict(raw)
        tid = str(row.get("id") or "").strip()
        if not tid:
            raise ValueError("tournament discovery row is missing id")
        signature = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
        if tid in seen:
            if seen[tid] != signature:
                raise ValueError(f"conflicting duplicate tournament discovery row: {tid}")
            duplicate_count += 1
            continue
        seen[tid] = signature
        out.append(row)
    out.sort(key=lambda row: (str(row.get("date") or ""), str(row["id"])))
    return out, duplicate_count


def _discovery_candidates(
    records: list[dict[str, Any]],
    *,
    scope: ScopePolicy,
    page_size: int,
    raw_record_count: int,
) -> tuple[tuple[str, ...], dict[str, Any]]:
    # The client concatenates raw pages before canonicalization. Duplicate
    # removal is not pagination termination evidence. Callers must preserve
    # the fetched cardinality; never infer it from the unique records here.
    if page_size <= 0 or raw_record_count < len(records):
        raise ValueError("invalid raw discovery pagination cardinality")
    valid_dates: list[datetime] = []
    candidate_ids: list[str] = []
    conservative_candidate_ids: list[str] = []
    invalid = 0
    wrong_game = 0

    for row in records:
        tid = str(row.get("id") or "").strip()
        game = str(row.get("game") or "").strip().upper()

        if not tid:
            invalid += 1
            continue

        try:
            date = parse_utc_datetime(
                row.get("date"),
                field_name="tournament.date",
            )
        except (TypeError, ValueError):
            invalid += 1

            # Discovery cannot prove the release window from this row.
            # Preserve same-game rows only as conservative fetch
            # candidates; final scope/eligibility is decided from fresh
            # tournament details by select_tournaments().
            if game == scope.game:
                candidate_ids.append(tid)
                conservative_candidate_ids.append(tid)
            continue

        # Preserve the historical discovery-completeness signal:
        # all valid dates contribute, including rows for another game.
        valid_dates.append(date)

        if game != scope.game:
            wrong_game += 1
            continue

        if scope.start_datetime <= date < scope.end_datetime:
            candidate_ids.append(tid)

    exhausted = (
        raw_record_count < page_size
        or (raw_record_count % page_size) != 0
    )

    if valid_dates:
        oldest = min(valid_dates)

        if oldest > scope.start_datetime and not exhausted:
            raise DiscoveryWindowIncompleteError(
                "discovery pagination did not reach the scope start; "
                "increase discovery_max_pages"
            )

        discovery_oldest = (
            oldest.isoformat().replace("+00:00", "Z")
        )
    else:
        # If discovery is exhausted, invalid-date same-game candidates
        # can still be resolved conservatively from fresh details.
        # If pagination is not exhausted, release-window completeness
        # still cannot be established.
        if not conservative_candidate_ids:
            raise DiscoveryWindowIncompleteError(
                "tournament discovery returned no valid dates"
            )

        if not exhausted:
            raise DiscoveryWindowIncompleteError(
                "discovery pagination returned no valid dates before "
                "reaching the scope boundary"
            )

        discovery_oldest = None

    diagnostics = {
        "discovery_rows": len(records),
        "discovery_oldest": discovery_oldest,
        "discovery_invalid_rows": invalid,
        "discovery_wrong_game_rows": wrong_game,
        "discovery_conservative_candidates": len(
            set(conservative_candidate_ids)
        ),
        "candidate_count": len(set(candidate_ids)),
    }

    return tuple(sorted(set(candidate_ids))), diagnostics


def _selection_record(details: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": details.get("id"),
        "game": details.get("game"),
        "format": details.get("format"),
        "date": details.get("date"),
        "is_public": details.get("isPublic"),
        "decklists": details.get("decklists"),
        "is_online": details.get("isOnline"),
        "platform": details.get("platform"),
    }


def _snapshot_refs_from_loaded(
    *,
    tournament_id: str,
    snapshot_id: str,
    loaded: Mapping[str, Any],
) -> tuple[RawPayloadRef, ...]:
    metadata = dict(loaded["metadata"])
    fetched_at = parse_utc_datetime(metadata["fetched_at"], field_name="fetched_at")
    payload_hashes = dict(metadata.get("payload_hashes") or {})
    return tuple(
        RawPayloadRef(
            payload_type=name,
            tournament_id=tournament_id,
            snapshot_id=snapshot_id,
            sha256=str(payload_hashes[name]),
            fetched_at=fetched_at,
            relative_path=(
                Path("tournaments") / tournament_id / "snapshots" / snapshot_id / f"{name}.json"
            ).as_posix(),
        )
        for name in PAYLOAD_TYPES
    )



def _observations_in_runs(raw_store: ImmutableRawStore) -> dict[tuple[str, str], datetime]:
    """Latest time each snapshot appears as read in the recorded runs."""
    seen: dict[tuple[str, str], datetime] = {}
    for path in raw_store.paths.runs.glob("*/raw_refs.json"):
        try:
            for ref in json.loads(path.read_text(encoding="utf-8"))["raw_refs"]:
                if ref["payload_type"] != "standings":
                    continue
                key = (str(ref["tournament_id"]), str(ref["snapshot_id"]))
                at = parse_utc_datetime(ref["fetched_at"], field_name="fetched_at")
                seen[key] = max(at, seen.get(key, at))
        except (OSError, TypeError, ValueError, KeyError):
            continue
    return seen


def _last_observation(
    raw_store: ImmutableRawStore, snapshot: TournamentRawSnapshot
) -> datetime:
    saved = raw_store.observed_at(snapshot.tournament_id, snapshot.snapshot_id)
    return max(filter(None, (saved, *(r.fetched_at for r in snapshot.refs if r.payload_type == "standings"))))


def _load_latest_valid_snapshot(
    raw_store: ImmutableRawStore,
    tournament_id: str,
) -> tuple[TournamentRawSnapshot, Mapping[str, Any]] | None:
    """Load the latest immutable raw snapshot only if it validates fully."""
    try:
        latest_id = raw_store.latest_snapshot_id(tournament_id)
        if not latest_id:
            return None

        loaded = raw_store.load_tournament_snapshot(
            tournament_id,
            latest_id,
            validate=True,
        )

        snapshot = TournamentRawSnapshot(
            tournament_id=tournament_id,
            snapshot_id=latest_id,
            refs=_snapshot_refs_from_loaded(
                tournament_id=tournament_id,
                snapshot_id=latest_id,
                loaded=loaded,
            ),
        )

        return snapshot, loaded

    except (
        FileNotFoundError,
        OSError,
        TypeError,
        ValueError,
        KeyError,
    ):
        # Invalid/missing prior raw evidence must never authorize reuse.
        return None


def _is_tournament_not_found(exc: Exception) -> bool:
    """Limitless answers an unknown id with 400 "Tournament not found."."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status == 404 or (
        status == 400 and "tournament not found" in str(response.text).lower()
    )


def _saved_but_unlisted(
    raw_store: ImmutableRawStore,
    client: Any,
    *,
    listed: Mapping[str, Any],
    scope: ScopePolicy,
) -> tuple[dict[str, dict[str, Any]], set[str], list[str]]:
    """Saved tournaments of this window that the paged listing did not return.

    The listing can skip rows between pages, so each one is asked for by id.
    Only a "not found" answer drops it; any other failure keeps the saved raw.
    """
    rows: dict[str, dict[str, Any]] = {}
    unreachable: set[str] = set()
    removed: list[str] = []
    for tid, saved in raw_store.iter_latest_details():
        if tid in listed or str(saved.get("game") or "").strip().upper() != scope.game:
            continue
        try:
            date = parse_utc_datetime(saved.get("date"), field_name="tournament.date")
        except (TypeError, ValueError):
            continue
        if not scope.start_datetime <= date <= scope.end_datetime:
            continue
        if _load_latest_valid_snapshot(raw_store, tid) is None:
            continue
        try:
            rows[tid] = client.get_tournament_details(tid, use_cache=False)
        except Exception as exc:
            if _is_tournament_not_found(exc):
                removed.append(tid)
                continue
            rows[tid] = saved
            unreachable.add(tid)
            logging.getLogger(__name__).warning("unlisted tournament %s kept from raw: %s", tid, exc)
    return rows, unreachable, sorted(removed)


def _import_settled_details(raw_store: ImmutableRawStore) -> None:
    """Once per store: reuse what earlier runs already observed after 72h.

    A selection-details snapshot keeps the time its content was first saved,
    so that time never overstates how settled the observation was.
    """
    marker = raw_store.paths.catalog / "settled-details-imported.json"
    if marker.exists():
        return
    found: dict[str, tuple[datetime, dict[str, Any]]] = {}
    root = raw_store.paths.catalog / "tournament-selection-details" / "snapshots"
    for snapshot in sorted(root.glob("[0-9a-f]*")):
        try:
            payload = json.loads((snapshot / "catalog.json").read_text(encoding="utf-8"))
            metadata = json.loads((snapshot / "metadata.json").read_text(encoding="utf-8"))
            if sha256_json(payload) != snapshot.name:
                continue
            observed = parse_utc_datetime(metadata["fetched_at"], field_name="fetched_at")
            rows = [dict(row) for row in payload["details"]]
        except (OSError, TypeError, ValueError, KeyError):
            continue
        for details in rows:
            age = _tournament_age_hours(details, acquisition_started_at=observed)
            tid = str(details.get("id") or "")
            if not tid or age is None or age < STABILITY_HORIZON_HOURS:
                continue
            if tid not in found or observed > found[tid][0]:
                found[tid] = (observed, details)
    for tid, (observed, details) in found.items():
        raw_store.save_settled_details(tid, details, observed_at=observed)
    _atomic_write_json(marker, {"imported_tournaments": len(found)})


def _tournament_age_hours(
    discovery_row: Mapping[str, Any],
    *,
    acquisition_started_at: datetime,
) -> float | None:
    """Age at the single frozen timestamp for the current LIVE run."""
    try:
        tournament_date = parse_utc_datetime(
            discovery_row.get("date"),
            field_name="tournament.date",
        )
    except (TypeError, ValueError):
        return None

    return (
        acquisition_started_at - tournament_date
    ).total_seconds() / 3600.0


def _stability_action(
    *,
    age_hours: float | None,
    has_valid_raw: bool,
    observed_settled: bool = True,
) -> str:
    """Return new/recent/final/stable/conservative under the frozen 72h policy."""
    # An unavailable discovery date can never authorize stable reuse.
    # Fresh details must resolve final release-window eligibility.
    if age_hours is None:
        return "conservative"

    if not has_valid_raw:
        return "new"

    if age_hours < STABILITY_HORIZON_HOURS:
        return "recent"

    # Raw last read while results could still change: read it once more.
    if not observed_settled:
        return "final"

    return "stable"

def _acquire_selected_snapshot(
    *,
    tournament_id: str,
    details: Mapping[str, Any],
    raw_store: ImmutableRawStore,
    client: LimitlessTournamentApiClient,
    fetched_at: datetime,
    reuse_latest_raw: bool,
    details_fetched_at: datetime | None = None,
) -> TournamentRawSnapshot:
    # Compatibility parameter only. LIVE freshness is decided by the
    # HTTP cache policy; prior raw content must never authorize skipping
    # standings or pairings source observation.
    _ = reuse_latest_raw

    standings = client.get_tournament_standings(
        tournament_id,
        use_cache=True,
    )
    pairings = client.get_tournament_pairings(
        tournament_id,
        use_cache=True,
    )

    # ImmutableRawStore performs content-addressed dedupe only AFTER
    # all three fresh payloads have been obtained.
    return raw_store.save_tournament_snapshot(
        tournament_id,
        details=details,
        standings=standings,
        pairings=pairings,
        fetched_at=fetched_at,
        details_fetched_at=details_fetched_at,
    )

def _reread_final(
    *,
    tournament_id: str,
    stored: Mapping[str, Any],
    raw_store: ImmutableRawStore,
    client: LimitlessTournamentApiClient,
    fetched_at: datetime,
) -> tuple[TournamentRawSnapshot, dict[str, Any]]:
    """The one read after the horizon. Raises without touching the stored raw."""
    details = client.get_tournament_details(tournament_id, use_cache=False)
    standings = client.get_tournament_standings(tournament_id, use_cache=False)
    pairings = client.get_tournament_pairings(tournament_id, use_cache=False)
    for name, fresh in (("standings", standings), ("pairings", pairings)):
        if stored[name] and not fresh:
            raise ValueError(f"final reread returned empty {name}")
    snapshot = raw_store.save_tournament_snapshot(
        tournament_id, details=details, standings=standings,
        pairings=pairings, fetched_at=fetched_at,
    )
    return snapshot, details


def _load_raw_ref(raw_store: ImmutableRawStore, ref: RawPayloadRef) -> Any:
    path = raw_store.paths.root / ref.relative_path
    if not path.exists():
        raise FileNotFoundError(f"offline replay missing raw ref: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    actual = sha256_json(payload)
    if actual != ref.sha256:
        raise ValueError(f"offline replay raw hash mismatch: {ref.relative_path}")
    return payload


def _raw_ref_from_manifest(item: Mapping[str, Any]) -> RawPayloadRef:
    return RawPayloadRef(
        payload_type=item["payload_type"],
        tournament_id=item.get("tournament_id"),
        snapshot_id=item["snapshot_id"],
        sha256=item["sha256"],
        fetched_at=parse_utc_datetime(item["fetched_at"], field_name="raw_ref.fetched_at"),
        relative_path=item["relative_path"],
    )


def _scope_from_manifest(payload: Mapping[str, Any]) -> ScopePolicy:
    item = payload["scope"]
    return ScopePolicy(
        policy_id=item["policy_id"],
        game=item["game"],
        format=item.get("format"),
        set_code=item["set_code"],
        set_name=item["set_name"],
        start_datetime=parse_utc_datetime(item["start"], field_name="scope.start"),
        end_datetime=parse_utc_datetime(item["end"], field_name="scope.end"),
        catalog_version=item["catalog_version"],
    )


def _manifest_provenance_for_live(
    *,
    scope: ScopePolicy,
    eligibility: EligibilityPolicy,
) -> tuple[str, EligibilityPolicy | None]:
    if (
        scope.game == "POCKET"
        and eligibility == EligibilityPolicy()
    ):
        return "1", None
    return "2", eligibility


def _eligibility_from_manifest(
    payload: Mapping[str, Any],
) -> EligibilityPolicy | None:
    schema_version = str(payload.get("schema_version") or "").strip()
    if schema_version != "2":
        return None

    item = payload["eligibility"]
    return EligibilityPolicy(
        policy_id=item["policy_id"],
        game=item["game"],
        allowed_formats=tuple(item["allowed_formats"]),
        require_public=item["require_public"],
        require_decklists=item["require_decklists"],
        require_online=item["require_online"],
        allowed_platforms=(
            tuple(item["allowed_platforms"])
            if item.get("allowed_platforms") is not None
            else None
        ),
    )


def _selection_from_manifest(payload: Mapping[str, Any]) -> TournamentSelection:
    item = payload["selection"]
    return TournamentSelection(
        tournament_ids=tuple(item.get("tournament_ids") or ()),
        exclusion_counts=dict(item.get("exclusion_counts") or {}),
        failures=tuple(item.get("failures") or ()),
    )


def _concat_or_empty(
    frames: list[pd.DataFrame],
    columns: tuple[str, ...],
) -> pd.DataFrame:
    """Concatenate with explicit pre-Pandas-change dtype inference.

    Empty frames and all-NA columns do not participate in concat dtype
    inference. Canonical columns are restored after concatenation.
    """
    prepared: list[pd.DataFrame] = []

    for frame in frames:
        if frame is None or frame.empty:
            continue

        prepared.append(
            frame.dropna(
                axis=1,
                how="all",
            )
        )

    if not prepared:
        return pd.DataFrame(
            columns=list(columns)
        )

    return (
        pd.concat(
            prepared,
            ignore_index=True,
        )
        .reindex(
            columns=list(columns)
        )
    )


def _normalize_selected(
    *,
    raw_store: ImmutableRawStore,
    selection: TournamentSelection,
    tournament_snapshot_ids: Mapping[str, str],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, int]]:
    tournament_frames: list[pd.DataFrame] = []
    participant_frames: list[pd.DataFrame] = []
    pairing_frames: list[pd.DataFrame] = []
    normalization_diagnostics = {
        "canonicalized_player2_bye_count": 0,
        "excluded_pairing_no_players_count": 0,
        "pairing_base_collision_count": 0,
        "pairing_rematch_occurrence_count": 0,
        "pairing_match_discriminator_count": 0,
        "pairing_table_fallback_count": 0,
        "pairing_deduplicated_count": 0,
        "pairing_unresolved_conflict_count": 0,
    }

    for tid in selection.tournament_ids:
        if tid not in tournament_snapshot_ids:
            raise FileNotFoundError(f"offline replay has no tournament snapshot ref for selected tournament: {tid}")
        snapshot_id = tournament_snapshot_ids[tid]
        loaded = raw_store.load_tournament_snapshot(tid, snapshot_id, validate=True)
        tournaments, participants, pairings = normalize_snapshot(
            tournament_id=tid,
            raw_snapshot_id=snapshot_id,
            details=loaded["details"],
            standings=loaded["standings"],
            pairings=loaded["pairings"],
            diagnostics=normalization_diagnostics,
        )
        tournament_frames.append(tournaments)
        participant_frames.append(participants)
        pairing_frames.append(pairings)

    tournaments = _concat_or_empty(tournament_frames, TOURNAMENT_COLUMNS)
    participants = _concat_or_empty(participant_frames, PARTICIPANT_COLUMNS)
    pairings = _concat_or_empty(pairing_frames, PAIRING_COLUMNS)

    tournament_ids = set(tournaments["tournament_id"].astype(str)) if not tournaments.empty else set()
    participant_fk_missing = (
        int((~participants["tournament_id"].astype(str).isin(tournament_ids)).sum())
        if not participants.empty
        else 0
    )
    pairing_fk_missing = (
        int((~pairings["tournament_id"].astype(str).isin(tournament_ids)).sum())
        if not pairings.empty
        else 0
    )
    if participant_fk_missing or pairing_fk_missing:
        raise ValueError("normalized tournament foreign-key invariant failed")

    return tournaments, participants, pairings, normalization_diagnostics


def _classification_by_tournament(
    tournaments: pd.DataFrame,
    participants: pd.DataFrame,
) -> tuple[dict[str, Any], ...]:
    for frame_name, frame in (
        ("tournaments", tournaments),
        ("participants", participants),
    ):
        if "tournament_id" not in frame.columns:
            raise KeyError(f"{frame_name} missing column: tournament_id")

    tournament_ids = sorted(
        {str(value).strip() for value in tournaments["tournament_id"].tolist()}
    )
    participant_ids = participants["tournament_id"].astype(str).str.strip()
    rows: list[dict[str, Any]] = []

    for tournament_id in tournament_ids:
        subset = participants.loc[participant_ids == tournament_id].copy()
        result = aggregate_meta(subset, tournaments)
        rows.append(
            {
                "tournament_id": tournament_id,
                "total_participants": result.total_participants,
                "classified_participants": result.classified_participants,
                "unclassified_participants": result.unclassified_participants,
                "classification_coverage": float(result.classification_coverage),
            }
        )
    return tuple(rows)


def _build_derivatives(
    tournaments: pd.DataFrame,
    participants: pd.DataFrame,
    pairings: pd.DataFrame,
    normalization_diagnostics: Mapping[str, int] | None = None,
    *,
    progress_label: str | None = None,
    progress_started_at: float | None = None,
) -> tuple[
    MetaAggregationResult,
    MatchAggregationResult,
    pd.DataFrame,
    pd.DataFrame,
    pd.DataFrame,
    AcquisitionContracts,
    NormalizedSummary,
    tuple[dict[str, Any], ...],
]:
    normalized = NormalizedSummary(
        tournaments_rows=len(tournaments),
        participants_rows=len(participants),
        pairings_rows=len(pairings),
        hashes={
            "tournaments": hash_dataframe(tournaments),
            "participants": hash_dataframe(participants),
            "pairings": hash_dataframe(pairings),
        },
        diagnostics=dict(normalization_diagnostics or {}),
    )

    if progress_label and progress_started_at is not None:
        log.info(
            "[%s] phase=normalized_hashes "
            "1/5 elapsed=%.2fs",
            progress_label,
            time.perf_counter()
            - progress_started_at,
        )

    meta_result = aggregate_meta(participants, tournaments)
    classification_by_tournament = _classification_by_tournament(tournaments, participants)

    if progress_label and progress_started_at is not None:
        log.info(
            "[%s] phase=meta_aggregation "
            "2/5 elapsed=%.2fs",
            progress_label,
            time.perf_counter()
            - progress_started_at,
        )

    match_result = aggregate_matchups(
        participants,
        pairings,
        tournaments,
    )

    if progress_label and progress_started_at is not None:
        log.info(
            "[%s] phase=matchup_aggregation "
            "3/5 elapsed=%.2fs",
            progress_label,
            time.perf_counter()
            - progress_started_at,
        )
    top_meta = adapt_top_meta_decklist(meta_result.meta)
    matchup_raw = adapt_matchup_raw(match_result.matchups)
    axis = tuple(zip(top_meta["Deck ID"].tolist(), top_meta["Deck"].tolist()))
    dense_score = materialize_dense_score(
        matchup_raw,
        axis,
    )

    if progress_label and progress_started_at is not None:
        log.info(
            "[%s] phase=dense_contract "
            "4/5 elapsed=%.2fs",
            progress_label,
            time.perf_counter()
            - progress_started_at,
        )

    contracts = build_acquisition_contracts(
        top_meta,
        matchup_raw,
        dense_score,
    )

    if progress_label and progress_started_at is not None:
        log.info(
            "[%s] phase=contract_hashes "
            "5/5 elapsed=%.2fs",
            progress_label,
            time.perf_counter()
            - progress_started_at,
        )
    return (
        meta_result,
        match_result,
        top_meta,
        matchup_raw,
        dense_score,
        contracts,
        normalized,
        classification_by_tournament,
    )


def _rate_limit_rows(client: Any) -> tuple[Mapping[str, Any], ...]:
    observations = getattr(client, "rate_limit_observations", ())
    rows = []
    for item in observations:
        fetched_at = getattr(item, "fetched_at", None)
        rows.append(
            {
                "fetched_at": (
                    fetched_at.isoformat().replace("+00:00", "Z")
                    if isinstance(fetched_at, datetime)
                    else str(fetched_at or "")
                ),
                "status_code": int(getattr(item, "status_code", 0)),
                "headers": dict(getattr(item, "headers", {}) or {}),
            }
        )
    return tuple(rows)



def _cache_diagnostics(client: Any) -> dict[str, int]:
    cache = getattr(client, "cache", None)
    if cache is None:
        return {}

    diagnostics: dict[str, int] = {}
    fields = {
        "cache_hits": "hit_count",
        "cache_misses": "miss_count",
        "expired_cache_misses": "expired_miss_count",
        "legacy_cache_misses": "legacy_miss_count",
    }

    for public_name, attr_name in fields.items():
        value = getattr(cache, attr_name, None)
        if value is not None:
            diagnostics[public_name] = int(value)

    return diagnostics

def _pairing_diagnostics(match_result: MatchAggregationResult) -> dict[str, int]:
    diagnostics = dict(match_result.pairing_exclusion_counts)
    tie_total = int(pd.to_numeric(match_result.matchups.get("T", pd.Series(dtype=int)), errors="coerce").fillna(0).sum())
    diagnostics["ties"] = tie_total // 2
    diagnostics["byes"] = int(diagnostics.get("bye", 0))
    diagnostics["unresolved"] = int(diagnostics.get("unresolved_result", 0))
    diagnostics["conflict"] = 0
    return {str(key): int(value) for key, value in diagnostics.items()}


def _persist_run(
    *,
    raw_store: ImmutableRawStore,
    run_id: str,
    manifest: AcquisitionManifest,
    diagnostics: Mapping[str, Any],
) -> None:
    run_root = raw_store.paths.runs / run_id
    _atomic_write_json(run_root / "manifest.json", manifest.to_dict())
    _atomic_write_json(run_root / "diagnostics.json", dict(diagnostics))


def _resolve_live_scope(
    *,
    catalog: ReleaseCatalog | None,
    resolved_scope: ScopePolicy | None,
    set_mode: str,
    set_code: str | None,
    acquisition_started_at: datetime,
    game: str,
    format: str | None,
) -> ScopePolicy:
    requested_game = str(game).strip().upper()
    requested_format = (
        None
        if format is None
        else str(format).strip().upper() or None
    )

    if resolved_scope is not None:
        if resolved_scope.game != requested_game:
            raise ValueError(
                "resolved_scope.game does not match requested game"
            )
        if resolved_scope.format != requested_format:
            raise ValueError(
                "resolved_scope.format does not match requested format"
            )
        return resolved_scope

    if catalog is None:
        raise ValueError(
            "release catalog is required when resolved_scope is absent"
        )

    release = resolve_release(
        catalog,
        mode=set_mode,
        code=set_code,
        acquisition_started_at=acquisition_started_at,
    )
    return scope_for_release(
        release,
        acquisition_started_at=acquisition_started_at,
        game=requested_game,
        format=requested_format,
    )


def _live_run(
    *,
    game: str,
    format: str | None,
    set_mode: str,
    set_code: str | None,
    resolved_scope: ScopePolicy | None,
    acquisition_started_at: datetime,
    raw_store: ImmutableRawStore,
    catalog: ReleaseCatalog | None,
    eligibility: EligibilityPolicy,
    client: LimitlessTournamentApiClient,
    run_id: str,
    software_git_revision: str,
    discovery_page_size: int,
    discovery_max_pages: int,
    reuse_latest_raw: bool,
    cache_ttl_min: float,
    now_fn: Callable[[], datetime],
) -> AcquisitionRunResult:
    scope = _resolve_live_scope(
        catalog=catalog,
        resolved_scope=resolved_scope,
        set_mode=set_mode,
        set_code=set_code,
        acquisition_started_at=acquisition_started_at,
        game=game,
        format=format,
    )

    catalog_ref: RawPayloadRef | None = None
    if catalog is not None:
        catalog_ref = raw_store.save_catalog_snapshot(
            "release-catalog",
            _catalog_payload(catalog),
            fetched_at=acquisition_started_at,
        )

    discovery_raw = client.list_tournaments(
        game=scope.game,
        format=None,
        page_size=discovery_page_size,
        max_pages=discovery_max_pages,
        # Frozen RF1 policy: discovery is always fresh per LIVE run.
        use_cache=False,
        stop_before=scope.start_datetime,
    )
    discovery, duplicate_discovery = _canonical_discovery_records(discovery_raw)
    candidate_ids, discovery_diag = _discovery_candidates(
        discovery,
        scope=scope,
        page_size=discovery_page_size,
        raw_record_count=len(discovery_raw),
    )
    discovery_ref = raw_store.save_catalog_snapshot(
        "tournament-discovery",
        discovery,
        fetched_at=now_fn(),
    )

    discovery_by_id = {
        str(row["id"]): row
        for row in discovery
    }

    unlisted, unreachable, removed = _saved_but_unlisted(
        raw_store, client, listed=discovery_by_id, scope=scope,
    )
    discovery_by_id.update(unlisted)
    candidate_ids = (*candidate_ids, *sorted(unlisted))

    details_by_id: dict[str, dict[str, Any]] = {}
    failures: dict[str, str] = {}

    age_hours_by_id: dict[str, float | None] = {}
    latest_valid_by_id: dict[
        str,
        tuple[TournamentRawSnapshot, Mapping[str, Any]] | None,
    ] = {}
    stability_action_by_id: dict[str, str] = {}
    stable_snapshot_by_id: dict[str, TournamentRawSnapshot] = {}
    _import_settled_details(raw_store)
    reused_details_at: dict[str, datetime] = {}
    run_observations: dict[tuple[str, str], datetime] | None = None
    final_rereads = 0
    final_reread_failures: dict[str, str] = {}

    for tid in candidate_ids:
        discovery_row = discovery_by_id[tid]

        age_hours = _tournament_age_hours(
            discovery_row,
            acquisition_started_at=acquisition_started_at,
        )
        latest_valid = _load_latest_valid_snapshot(
            raw_store,
            tid,
        )

        if tid in unreachable:
            assert latest_valid is not None
            snapshot, loaded = latest_valid
            age_hours_by_id[tid] = age_hours
            latest_valid_by_id[tid] = latest_valid
            stability_action_by_id[tid] = "stable"
            details_by_id[tid] = dict(loaded["details"])
            stable_snapshot_by_id[tid] = snapshot
            continue

        observed_settled = True
        if latest_valid is not None and age_hours is not None and age_hours >= STABILITY_HORIZON_HOURS:
            snapshot, loaded = latest_valid
            settled_from = acquisition_started_at - timedelta(hours=age_hours - STABILITY_HORIZON_HOURS)
            observed = _last_observation(raw_store, snapshot)
            if observed < settled_from:
                # Older stores: the runs may prove a later identical read.
                if run_observations is None:
                    run_observations = _observations_in_runs(raw_store)
                observed = max(observed, run_observations.get((tid, snapshot.snapshot_id), observed))
            observed_settled = observed >= settled_from
            latest_valid = (replace(snapshot, refs=tuple(
                ref if ref.payload_type == "details" else replace(ref, fetched_at=max(ref.fetched_at, observed))
                for ref in snapshot.refs)), loaded)

        action = _stability_action(
            age_hours=age_hours,
            has_valid_raw=latest_valid is not None,
            observed_settled=observed_settled,
        )

        age_hours_by_id[tid] = age_hours
        latest_valid_by_id[tid] = latest_valid
        stability_action_by_id[tid] = action

        if action == "stable":
            assert latest_valid is not None
            snapshot, loaded = latest_valid

            # Stable tournament: zero tournament payload GETs.
            # Existing frozen details are used only for deterministic
            # eligibility/selection.
            details_by_id[tid] = dict(loaded["details"])
            stable_snapshot_by_id[tid] = snapshot
            continue

        if action == "final":
            assert latest_valid is not None
            snapshot, loaded = latest_valid
            # Saved tournament by tournament, so an interrupted run resumes here.
            try:
                stable_snapshot_by_id[tid], details_by_id[tid] = _reread_final(
                    tournament_id=tid, stored=loaded, raw_store=raw_store,
                    client=client, fetched_at=now_fn(),
                )
                final_rereads += 1
            except Exception as exc:
                # Keep the valid raw; it stays not final and is tried again.
                stable_snapshot_by_id[tid] = snapshot
                details_by_id[tid] = dict(loaded["details"])
                final_reread_failures[tid] = f"{type(exc).__name__}: {exc}"
                logging.getLogger(__name__).warning("final reread failed for %s: %s", tid, exc)
            continue

        # Settled tournament without raw: its details are already known unless
        # the listing changed. Scope and eligibility are still applied below.
        settled = age_hours is not None and age_hours >= STABILITY_HORIZON_HOURS
        known = raw_store.load_settled_details(tid) if action == "new" and settled else None
        if known is not None and all(
            known[0].get(k) == discovery_row.get(k) for k in ("game", "format", "date")
        ):
            details_by_id[tid], reused_details_at[tid] = known
            continue

        try:
            # New/recent/conservative tournament: details are observed fresh.
            details_by_id[tid] = client.get_tournament_details(
                tid,
                use_cache=True,
            )
            if settled:
                raw_store.save_settled_details(tid, details_by_id[tid], observed_at=now_fn())
        except Exception as exc:
            failures[tid] = f"{type(exc).__name__}: {exc}"

    selection_rows = [_selection_record(details_by_id[tid]) for tid in sorted(details_by_id)]
    selection_rows.extend({"id": tid} for tid in sorted(failures))
    selection = select_tournaments(
        selection_rows,
        scope=scope,
        eligibility=eligibility,
        acquisition_failures=failures,
    )

    selected_ids = set(selection.tournament_ids)

    tournaments_new = sum(
        1
        for tid in selected_ids
        if stability_action_by_id.get(tid) == "new"
    )
    tournaments_recent_refetched = sum(
        1
        for tid in selected_ids
        if stability_action_by_id.get(tid) == "recent"
    )
    tournaments_stable_reused = sum(
        1
        for tid in selected_ids
        if stability_action_by_id.get(tid) == "stable"
    )
    tournaments_conservative_refetched = sum(
        1
        for tid in selected_ids
        if stability_action_by_id.get(tid) == "conservative"
    )

    selection_details_ref = raw_store.save_catalog_snapshot(
        "tournament-selection-details",
        {
            "details": [details_by_id[tid] for tid in sorted(details_by_id)],
            "failures": {tid: failures[tid] for tid in sorted(failures)},
        },
        fetched_at=now_fn(),
    )

    raw_refs: list[RawPayloadRef] = [
        discovery_ref,
        selection_details_ref,
    ]
    if catalog_ref is not None:
        raw_refs.insert(0, catalog_ref)
    snapshot_ids: dict[str, str] = {}
    reused_snapshot_count = 0

    for tid in selection.tournament_ids:
        details = details_by_id.get(tid)
        if details is None:
            raise AcquisitionPipelineError(
                f"selected tournament has no details payload: {tid}"
            )

        latest_valid = latest_valid_by_id.get(tid)
        previous_snapshot_id = (
            latest_valid[0].snapshot_id
            if latest_valid is not None
            else None
        )

        stable_snapshot = stable_snapshot_by_id.get(tid)

        if stable_snapshot is not None:
            # Explicit frozen-raw reuse. No details/standings/pairings GET.
            snapshot = stable_snapshot
        else:
            # New/recent/conservative path.
            # details was already observed fresh above; standings/pairings
            # must also be observed fresh through the HTTP freshness policy.
            snapshot = _acquire_selected_snapshot(
                tournament_id=tid,
                details=details,
                raw_store=raw_store,
                client=client,
                fetched_at=now_fn(),
                reuse_latest_raw=reuse_latest_raw,
                details_fetched_at=reused_details_at.get(tid),
            )

        if (
            previous_snapshot_id is not None
            and snapshot.snapshot_id == previous_snapshot_id
        ):
            reused_snapshot_count += 1

        snapshot_ids[tid] = snapshot.snapshot_id
        raw_refs.extend(snapshot.refs)

    raw_refs_tuple = tuple(raw_refs)
    raw_store.write_run_raw_refs(
        run_id,
        tournament_ids=selection.tournament_ids,
        refs=raw_refs_tuple,
    )


    tournaments, participants, pairings, normalization_diagnostics = _normalize_selected(
        raw_store=raw_store,
        selection=selection,
        tournament_snapshot_ids=snapshot_ids,
    )



    (
        meta_result,
        match_result,
        top_meta,
        matchup_raw,
        dense_score,
        contracts,
        normalized,
        classification_by_tournament,
    ) = _build_derivatives(
        tournaments,
        participants,
        pairings,
        normalization_diagnostics=normalization_diagnostics,
    )


    aggregation = AggregationSummary(
        total_participants=meta_result.total_participants,
        classified_participants=meta_result.classified_participants,
        unclassified_participants=meta_result.unclassified_participants,
        comparable_matches=match_result.comparable_matches,
        pairing_exclusion_counts=match_result.pairing_exclusion_counts,
        deck_identity_diagnostics={
            "label_resolution": meta_result.label_resolution,
            "duplicate_display_names": {
                name: list(deck_ids)
                for name, deck_ids in meta_result.duplicate_display_names.items()
            }
        },
    )
    manifest_schema_version, manifest_eligibility = (
        _manifest_provenance_for_live(
            scope=scope,
            eligibility=eligibility,
        )
    )
    manifest = AcquisitionManifest(
        schema_version=manifest_schema_version,
        run_id=run_id,
        created_at=now_fn(),
        acquisition_started_at=acquisition_started_at,
        source=SOURCE_NAME,
        software_git_revision=software_git_revision,
        scope=scope,
        selection=selection,
        raw=RawSummary(snapshot_refs=raw_refs_tuple),
        normalized=normalized,
        aggregation=aggregation,
        rate_limit_observations=_rate_limit_rows(client),
        contracts=contracts,
        eligibility=manifest_eligibility,
    )
    manifest.to_json()

    diagnostics = {
        "execution_mode": "live",
        "run_id": run_id,
        "catalog_version": scope.catalog_version,
        "scope_start": scope.start_datetime.isoformat().replace("+00:00", "Z"),
        "scope_end": scope.end_datetime.isoformat().replace("+00:00", "Z"),
        "selected_tournament_count": selection.included_count,
        "selected_tournament_ids": list(selection.tournament_ids),
        "selection_exclusion_counts": dict(selection.exclusion_counts),
        "selection_failures": list(selection.failures),
        "raw_ref_count": len(raw_refs_tuple),
        "reused_tournament_snapshots": reused_snapshot_count,
        "settled_details_reused": len(reused_details_at),
        "tournaments_final_reread": final_rereads,
        "final_reread_failures": sorted(final_reread_failures),
        "effective_cache_ttl_min": float(cache_ttl_min),
        "stability_horizon_hours": STABILITY_HORIZON_HOURS,
        "tournaments_discovered": len(discovery),
        "unlisted_kept": sorted(unlisted),
        "unlisted_removed": removed,
        "tournaments_new": tournaments_new,
        "tournaments_recent_refetched": tournaments_recent_refetched,
        "tournaments_stable_reused": tournaments_stable_reused,
        "tournaments_conservative_refetched": (
            tournaments_conservative_refetched
        ),
        **_cache_diagnostics(client),
        **({"network_calls": int(client.network_attempt_count)}
           if scope.game == "PTCG" and hasattr(client, "network_attempt_count") else {}),
        "normalized_row_counts": {
            "tournaments": normalized.tournaments_rows,
            "participants": normalized.participants_rows,
            "pairings": normalized.pairings_rows,
        },
        "normalized_hashes": dict(normalized.hashes),
        "normalization_diagnostics": dict(normalized.diagnostics),
        "meta_rows": len(top_meta),
        "classified_participants": meta_result.classified_participants,
        "classification_by_tournament": [
            dict(item) for item in classification_by_tournament
        ],
        "known_deck_matches": match_result.comparable_matches,
        "pairing_diagnostics": _pairing_diagnostics(match_result),
        "deck_identity_diagnostics": {
            "label_resolution": meta_result.label_resolution,
            "duplicate_display_names": {
                name: list(deck_ids)
                for name, deck_ids in meta_result.duplicate_display_names.items()
            }
        },
        "contract_hashes": {
            "top_meta_decklist": contracts.top_meta_decklist.sha256,
            "matchup_raw": contracts.matchup_raw.sha256,
            "dense_score": contracts.dense_score.sha256,
        },
        "contract_row_counts": {
            "top_meta_decklist": contracts.top_meta_decklist.row_count,
            "matchup_raw": contracts.matchup_raw.row_count,
            "dense_score": contracts.dense_score.row_count,
        },
        "discovery_duplicate_rows": duplicate_discovery,
        **discovery_diag,
    }
    _persist_run(raw_store=raw_store, run_id=run_id, manifest=manifest, diagnostics=diagnostics)
    return AcquisitionRunResult(
        contracts=contracts,
        manifest=manifest,
        diagnostics=diagnostics,
        frames=AcquisitionFrames(
            top_meta_decklist=top_meta,
            matchup_raw=matchup_raw,
            dense_score=dense_score,
        ),
    )


def _offline_run(
    *,
    game: str,
    format: str | None,
    set_code: str | None,
    resolved_scope: ScopePolicy | None,
    acquisition_started_at: datetime | None,
    raw_store: ImmutableRawStore,
    catalog: ReleaseCatalog | None,
    run_id: str,
    replay_run_id: str,
    software_git_revision: str,
    now_fn: Callable[[], datetime],
) -> AcquisitionRunResult:
    offline_started_at = time.perf_counter()

    source_manifest_path = raw_store.paths.runs / replay_run_id / "manifest.json"
    if not source_manifest_path.exists():
        raise FileNotFoundError(f"offline replay manifest not found: {source_manifest_path}")
    source_payload = json.loads(source_manifest_path.read_text(encoding="utf-8"))
    validate_manifest_dict(source_payload)
    source_schema_version = str(source_payload["schema_version"]).strip()
    source_eligibility = _eligibility_from_manifest(source_payload)
    scope = _scope_from_manifest(source_payload)
    selection = _selection_from_manifest(source_payload)
    source_started = parse_utc_datetime(
        source_payload["acquisition_started_at"],
        field_name="acquisition_started_at",
    )

    if str(game).strip().upper() != scope.game:
        raise ValueError("offline replay game does not match source manifest scope")
    requested_format = None if format is None else str(format).strip().upper() or None
    if requested_format != scope.format:
        raise ValueError("offline replay format does not match source manifest scope")
    if set_code is not None and str(set_code).strip() != scope.set_code:
        raise ValueError("offline replay set_code does not match source manifest scope")
    if acquisition_started_at is not None:
        requested_started = require_utc(acquisition_started_at, field_name="acquisition_started_at")
        if requested_started != source_started:
            raise ValueError("offline replay acquisition_started_at must match the frozen source manifest")
    if resolved_scope is not None:
        if resolved_scope != scope:
            raise ValueError(
                "offline replay resolved_scope does not match source manifest scope"
            )
    elif catalog is None:
        raise ValueError(
            "release catalog is required for legacy offline replay"
        )
    elif catalog.catalog_version != scope.catalog_version:
        raise ValueError(
            "offline replay release catalog version does not match source manifest scope"
        )

    refs = tuple(
        _raw_ref_from_manifest(item)
        for item in source_payload["raw"]["snapshot_refs"]
    )

    total_refs = len(refs)

    for index, ref in enumerate(
        refs,
        start=1,
    ):
        _load_raw_ref(raw_store, ref)

        if (
            index == 1
            or index % 50 == 0
            or index == total_refs
        ):
            log.info(
                "[OFFLINE] phase=raw_validate "
                "%d/%d elapsed=%.2fs",
                index,
                total_refs,
                time.perf_counter()
                - offline_started_at,
            )

    snapshot_ids: dict[str, str] = {}
    by_tid_types: dict[str, set[str]] = {}
    for ref in refs:
        if ref.tournament_id is None or ref.payload_type not in PAYLOAD_TYPES:
            continue
        existing = snapshot_ids.get(ref.tournament_id)
        if existing is not None and existing != ref.snapshot_id:
            raise ValueError(f"offline replay contains multiple snapshots for tournament {ref.tournament_id}")
        snapshot_ids[ref.tournament_id] = ref.snapshot_id
        by_tid_types.setdefault(ref.tournament_id, set()).add(ref.payload_type)

    for tid in selection.tournament_ids:
        if by_tid_types.get(tid) != set(PAYLOAD_TYPES):
            raise FileNotFoundError(f"offline replay has incomplete raw refs for selected tournament: {tid}")

    raw_store.write_run_raw_refs(run_id, tournament_ids=selection.tournament_ids, refs=refs)
    log.info(
        "[OFFLINE] phase=normalize "
        "0/%d elapsed=%.2fs",
        len(selection.tournament_ids),
        time.perf_counter()
        - offline_started_at,
    )

    tournaments, participants, pairings, normalization_diagnostics = _normalize_selected(
        raw_store=raw_store,
        selection=selection,
        tournament_snapshot_ids=snapshot_ids,
    )

    log.info(
        "[OFFLINE] phase=normalize "
        "%d/%d elapsed=%.2fs",
        len(selection.tournament_ids),
        len(selection.tournament_ids),
        time.perf_counter()
        - offline_started_at,
    )
    (
        meta_result,
        match_result,
        top_meta,
        matchup_raw,
        dense_score,
        contracts,
        normalized,
        classification_by_tournament,
    ) = _build_derivatives(
        tournaments,
        participants,
        pairings,
        normalization_diagnostics=normalization_diagnostics,
        progress_label="OFFLINE",
        progress_started_at=offline_started_at,
    )

    aggregation = AggregationSummary(
        total_participants=meta_result.total_participants,
        classified_participants=meta_result.classified_participants,
        unclassified_participants=meta_result.unclassified_participants,
        comparable_matches=match_result.comparable_matches,
        pairing_exclusion_counts=match_result.pairing_exclusion_counts,
        deck_identity_diagnostics={
            "label_resolution": meta_result.label_resolution,
            "duplicate_display_names": {
                name: list(deck_ids)
                for name, deck_ids in meta_result.duplicate_display_names.items()
            }
        },
    )
    manifest = AcquisitionManifest(
        schema_version=source_schema_version,
        run_id=run_id,
        created_at=now_fn(),
        acquisition_started_at=source_started,
        source=SOURCE_NAME,
        software_git_revision=software_git_revision,
        scope=scope,
        selection=selection,
        raw=RawSummary(snapshot_refs=refs),
        normalized=normalized,
        aggregation=aggregation,
        rate_limit_observations=(),
        contracts=contracts,
        eligibility=source_eligibility,
    )
    manifest.to_json()

    diagnostics = {
        "execution_mode": "offline",
        "run_id": run_id,
        "replay_run_id": replay_run_id,
        "catalog_version": scope.catalog_version,
        "scope_start": scope.start_datetime.isoformat().replace("+00:00", "Z"),
        "scope_end": scope.end_datetime.isoformat().replace("+00:00", "Z"),
        "selected_tournament_count": selection.included_count,
        "selected_tournament_ids": list(selection.tournament_ids),
        "network_calls": 0,
        "raw_ref_count": len(refs),
        "normalized_row_counts": {
            "tournaments": normalized.tournaments_rows,
            "participants": normalized.participants_rows,
            "pairings": normalized.pairings_rows,
        },
        "normalized_hashes": dict(normalized.hashes),
        "normalization_diagnostics": dict(normalized.diagnostics),
        "meta_rows": len(top_meta),
        "classified_participants": meta_result.classified_participants,
        "classification_by_tournament": [
            dict(item) for item in classification_by_tournament
        ],
        "known_deck_matches": match_result.comparable_matches,
        "pairing_diagnostics": _pairing_diagnostics(match_result),
        "deck_identity_diagnostics": {
            "label_resolution": meta_result.label_resolution,
            "duplicate_display_names": {
                name: list(deck_ids)
                for name, deck_ids in meta_result.duplicate_display_names.items()
            }
        },
        "contract_hashes": {
            "top_meta_decklist": contracts.top_meta_decklist.sha256,
            "matchup_raw": contracts.matchup_raw.sha256,
            "dense_score": contracts.dense_score.sha256,
        },
        "contract_row_counts": {
            "top_meta_decklist": contracts.top_meta_decklist.row_count,
            "matchup_raw": contracts.matchup_raw.row_count,
            "dense_score": contracts.dense_score.row_count,
        },
    }
    _persist_run(raw_store=raw_store, run_id=run_id, manifest=manifest, diagnostics=diagnostics)
    return AcquisitionRunResult(
        contracts=contracts,
        manifest=manifest,
        diagnostics=diagnostics,
        frames=AcquisitionFrames(
            top_meta_decklist=top_meta,
            matchup_raw=matchup_raw,
            dense_score=dense_score,
        ),
    )


def run_limitless_api_acquisition(
    *,
    game: str = "POCKET",
    format: str | None = "STANDARD",
    set_mode: str = "auto",
    set_code: str | None = None,
    resolved_scope: ScopePolicy | None = None,
    acquisition_started_at: datetime | None = None,
    execution_mode: str = "live",
    raw_store_root: str | Path = "data/raw/limitless_api",
    release_catalog: ReleaseCatalog | str | Path | None = None,
    client: LimitlessTournamentApiClient | None = None,
    cache_root: str | Path = "cache/limitless_api",
    cache_ttl_min: float = 0.0,
    min_request_interval_seconds: float = 0.0,
    eligibility: EligibilityPolicy | None = None,
    run_id: str | None = None,
    replay_run_id: str | None = None,
    software_git_revision: str | None = None,
    discovery_page_size: int = 50,
    discovery_max_pages: int = 20,
    reuse_latest_raw: bool = True,
    now_fn: Callable[[], datetime] | None = None,
) -> AcquisitionRunResult:
    """Run the isolated Limitless Tournament API acquisition pipeline through public contracts/manifest only."""
    mode = str(execution_mode).strip().lower()
    if mode not in {"live", "offline"}:
        raise ValueError("execution_mode must be 'live' or 'offline'")
    if discovery_page_size <= 0:
        raise ValueError("discovery_page_size must be positive")
    if discovery_max_pages <= 0:
        raise ValueError("discovery_max_pages must be positive")
    if float(cache_ttl_min) < 0:
        raise ValueError("cache_ttl_min must be non-negative")
    if float(min_request_interval_seconds) < 0:
        raise ValueError(
            "min_request_interval_seconds must be non-negative"
        )

    now = now_fn or (lambda: datetime.now(UTC))
    catalog = (
        None
        if resolved_scope is not None
        else _coerce_catalog(release_catalog)
    )
    raw_store = ImmutableRawStore(raw_store_root)
    revision = str(software_git_revision or _git_revision()).strip() or "UNKNOWN"
    rid = str(run_id or "").strip()
    if not rid:
        stamp = now().astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        rid = f"limitless-api-{mode}-{stamp}"

    if mode == "offline":
        replay_id = str(replay_run_id or "").strip()
        if not replay_id:
            raise ValueError("replay_run_id is required in offline mode")
        return _offline_run(
            game=game,
            format=format,
            set_code=set_code,
            resolved_scope=resolved_scope,
            acquisition_started_at=acquisition_started_at,
            raw_store=raw_store,
            catalog=catalog,
            run_id=rid,
            replay_run_id=replay_id,
            software_git_revision=revision,
            now_fn=now,
        )

    started = require_utc(
        acquisition_started_at or now(),
        field_name="acquisition_started_at",
    )
    policy = eligibility or EligibilityPolicy(game=game)
    own_client = client is None
    api_client = client or LimitlessTournamentApiClient(
        min_request_interval_seconds=float(
            min_request_interval_seconds
        ),
        cache=FileJsonCache(
            cache_root,
            ttl_min=float(cache_ttl_min),
            now_fn=now,
        ),
    )
    effective_cache_ttl_min = float(
        getattr(
            getattr(api_client, "cache", None),
            "ttl_min",
            cache_ttl_min,
        )
    )
    try:
        return _live_run(
            game=game,
            format=format,
            set_mode=set_mode,
            set_code=set_code,
            resolved_scope=resolved_scope,
            acquisition_started_at=started,
            raw_store=raw_store,
            catalog=catalog,
            eligibility=policy,
            client=api_client,
            run_id=rid,
            software_git_revision=revision,
            discovery_page_size=discovery_page_size,
            discovery_max_pages=discovery_max_pages,
            reuse_latest_raw=reuse_latest_raw,
            cache_ttl_min=effective_cache_ttl_min,
            now_fn=now,
        )
    finally:
        if own_client:
            api_client.close()


__all__ = [
    "AcquisitionPipelineError",
    "AcquisitionRunResult",
    "DiscoveryWindowIncompleteError",
    "run_limitless_api_acquisition",
]
