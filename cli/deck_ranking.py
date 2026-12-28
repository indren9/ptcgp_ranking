from __future__ import annotations

import argparse
import logging
from pathlib import Path
import sys
from typing import Sequence

from pipelines.deck_ranking import AwaitingTournamentData, run_deck_ranking
from storage.onedrive_publisher import (
    onedrive_publication_enabled,
    publish_pocket_result,
)


log = logging.getLogger("ptcgp")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m cli.deck_ranking",
        description="Run the PTCGP deck ranking pipeline.",
    )
    subparsers = parser.add_subparsers(dest="command")

    run = subparsers.add_parser("run", help="Run the deck ranking pipeline.")
    run.add_argument("--base-dir", default=".", help="Project root. Default: current directory.")
    run.add_argument("--config", default="config/pocket.yaml", help="Config YAML path, relative to base-dir if needed.")
    run.add_argument(
        "--output-dir",
        default=None,
        help="Override paths.output_dir for this run. Relative paths are resolved from --base-dir.",
    )
    run.add_argument("--heatmap-top-n", type=int, default=10, help="Number of decks to include in the WR heatmap.")
    run.add_argument("--skip-scrape", action="store_true", help="Skip scraping and read existing contract files.")
    run.add_argument("--skip-core", action="store_true", help="Skip core matrix rebuild.")
    run.add_argument("--skip-mars", action="store_true", help="Skip MARS ranking.")
    run.add_argument("--skip-heatmap", action="store_true", help="Skip WR heatmap generation.")
    run.add_argument("--skip-report", action="store_true", help="Skip Excel report generation.")
    run.add_argument("--progress", action="store_true", help="Show a tqdm progress bar during matchup scraping.")
    # Inert unless explicitly activated by the dedicated private launcher in G4.
    run.add_argument("--private-pocket-backup", action="store_true",
                     help="Private Pocket LIVE only: independently archive canonical RAW.")
    run.add_argument("--pocket-backup-dir", default=None)
    run.add_argument("--pocket-backup-stage", default=None)
    run.add_argument("--pocket-backup-receipts", default=None)
    run.set_defaults(func=_run_command)

    return parser


def _run_command(args: argparse.Namespace) -> int:
    base_dir = Path(args.base_dir).resolve()
    backup = None
    roots = (args.pocket_backup_dir, args.pocket_backup_stage, args.pocket_backup_receipts)
    if args.private_pocket_backup:
        if not all(roots) or args.skip_scrape:
            raise ValueError(
                "private Pocket backup requires all three explicit roots and LIVE acquisition"
            )
        if not all(Path(root).is_absolute() for root in roots):
            raise ValueError("private Pocket backup roots must be absolute")
        from storage.pocket_backup import PocketBackupSettings
        backup = PocketBackupSettings(
            archive_root=Path(args.pocket_backup_dir),
            staging_root=Path(args.pocket_backup_stage),
            receipt_root=Path(args.pocket_backup_receipts),
        )
    elif any(roots):
        raise ValueError("Pocket backup roots require --private-pocket-backup")
    result = run_deck_ranking(
        base_dir=base_dir,
        config_path=args.config,
        output_dir=args.output_dir,
        run_scrape=not args.skip_scrape,
        run_core=False if args.skip_core else None,
        run_mars=not args.skip_mars,
        run_heatmap=not args.skip_heatmap,
        run_report=not args.skip_report,
        heatmap_top_n=args.heatmap_top_n,
        show_progress=args.progress,
        **({"private_pocket_backup": backup} if backup is not None else {}),
    )
    if backup is not None:
        receipt = result.diagnostics.get("pocket_backup", {})
        log.warning(
            "POCKET_BACKUP_STATUS = %s | independent_backup_exit_code=%s | "
            "ranking proceeds subject to original QA; receipt=%s",
            receipt.get("status", "UNKNOWN"),
            receipt.get("backup_exit_code", 22),
            receipt.get("receipt_path", "UNAVAILABLE"),
        )
    log.info("[DONE] outputs=%d | frames=%d", len(result.outputs), len(result.frames))
    log.info("LOCAL_PRODUCTION = PASS")
    if onedrive_publication_enabled(getattr(result, "cfg", {})):
        try:
            publication = publish_pocket_result(result)
        except Exception:
            log.exception("ONEDRIVE_PUBLICATION = FAIL")
            raise
        log.info(
            "ONEDRIVE_PUBLICATION = %s | published=%d | skipped_identical=%d",
            publication.status,
            len(publication.published),
            len(publication.skipped_identical),
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0] not in {"run", "-h", "--help"}:
        raw_args.insert(0, "run")
    args = parser.parse_args(raw_args)
    if args.command is None:
        args = parser.parse_args(["run"])

    try:
        return int(args.func(args))
    except AwaitingTournamentData as exc:
        # Expected right after a release: nothing to produce, not a failure.
        log.warning("ATTESA_DATI | %s", exc)
        return 0
    except Exception:
        log.exception("[FAILED] deck ranking pipeline")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
