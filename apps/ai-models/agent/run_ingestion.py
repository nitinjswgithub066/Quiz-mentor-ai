"""Milestone 2 ingestion runner: claim pending sources, fetch raw HTML, update Neon status."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import requests

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.database.connection import get_connection, init_schema, load_env
from agent.source_fetcher import (
    DEFAULT_MAX_BYTES,
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT_SECONDS,
    ProcessResult,
    claim_pending_sources,
    process_source,
)
from agent.source_registry import list_sources, load_sources_from_csv, register_sources

MILESTONE_1_TITLES = [
    "Python Documentation",
    "JavaScript Guide",
    "GNU C Language Manual",
]


def configure_logging() -> logging.Logger:
    """Configure clean console logging for source ingestion."""
    logging.basicConfig(
        level=logging.INFO,
        format="[%(levelname)s] %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
        force=True,
    )
    return logging.getLogger("quizmentor.ingestion")


def run_ingestion_batch(
    *,
    limit: int = 10,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_retries: int = DEFAULT_MAX_RETRIES,
    sync_mode: str | None = None,
) -> dict:
    """Run one Milestone 2 source-fetching batch against Neon PostgreSQL."""
    log = configure_logging()

    print("=" * 48)
    print("          QUIZMENTOR AI - SOURCE FETCHER")
    print("=" * 48)
    print()

    load_env()
    log.info("Starting QuizMentor AI source ingestion batch (limit=%d).", limit)
    log.info("Connecting to Neon PostgreSQL...")

    results: list[ProcessResult] = []
    all_rows: list[dict] = []

    with get_connection() as conn:
        init_schema(conn)
        print("[SUCCESS] Database connection established.\n")

        if sync_mode == "smoke":
            selected = load_sources_from_csv(only_titles=MILESTONE_1_TITLES)
            inserted, skipped = register_sources(conn, selected)
            log.info("CSV smoke-test sync complete: inserted=%d, skipped=%d", inserted, skipped)
        elif sync_mode == "all":
            selected = load_sources_from_csv()
            inserted, skipped = register_sources(conn, selected)
            log.info("CSV full sync complete: inserted=%d, skipped=%d", inserted, skipped)

        log.info("Retrieving pending sources (limit=%d)...", limit)
        claimed_sources = claim_pending_sources(conn, limit=limit)
        log.info("Found %d pending source(s).", len(claimed_sources))
        print()

        with requests.Session() as session:
            for source in claimed_sources:
                result = process_source(
                    conn,
                    source,
                    session=session,
                    timeout=timeout,
                    max_bytes=max_bytes,
                    max_retries=max_retries,
                    mark_processing_if_pending=False,
                )
                results.append(result)
                if result.status == "processing" and result.file_path:
                    print(
                        f"[SUCCESS] Raw HTML saved: {Path(result.file_path).name} "
                        f"(hash={result.content_hash})"
                    )
                else:
                    print(f"[ERROR] Failed source ID {result.source_id}: {result.error_message}")
                print()

        all_rows = list_sources(conn)

    succeeded = sum(1 for r in results if r.status == "processing")
    failed = sum(1 for r in results if r.status == "failed")
    log.info(
        "Ingestion batch completed: total=%d, succeeded=%d, failed=%d",
        len(claimed_sources),
        succeeded,
        failed,
    )

    print("=" * 48)
    print("                 INGESTION SUMMARY")
    print("=" * 48)
    print()
    print(f"Total pending sources claimed: {len(claimed_sources)}")
    print(f"Successfully fetched: {succeeded}")
    print(f"Failed: {failed}")
    print(f"Raw files saved: {succeeded}")
    print()
    print("Database status:")
    for row in all_rows:
        print(f"Source {row['id']} ({row['title']}): {row['status']}")
    print()
    print("=" * 48)

    return {
        "claimed": len(claimed_sources),
        "succeeded": succeeded,
        "failed": failed,
        "results": results,
        "all_rows": all_rows,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for Milestone 2 ingestion."""
    parser = argparse.ArgumentParser(
        description="QuizMentor AI — Milestone 2 Source Fetcher",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum number of pending sources to claim per run (default: 10).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"HTTP request timeout in seconds (default: {DEFAULT_TIMEOUT_SECONDS}).",
    )
    parser.add_argument(
        "--max-bytes",
        type=int,
        default=DEFAULT_MAX_BYTES,
        help=f"Maximum download size per source in bytes (default: {DEFAULT_MAX_BYTES}).",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=DEFAULT_MAX_RETRIES,
        help=f"Max retries for transient network/5xx errors (default: {DEFAULT_MAX_RETRIES}).",
    )
    sync_group = parser.add_mutually_exclusive_group()
    sync_group.add_argument(
        "--sync-smoke",
        action="store_true",
        help="Ensure the 3 smoke-test CSV sources are registered before fetching.",
    )
    sync_group.add_argument(
        "--sync-all",
        action="store_true",
        help="Ensure all CSV sources are registered (without duplicates) before fetching.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    sync_mode = "smoke" if args.sync_smoke else ("all" if args.sync_all else None)
    run_ingestion_batch(
        limit=args.limit,
        timeout=args.timeout,
        max_bytes=args.max_bytes,
        max_retries=args.max_retries,
        sync_mode=sync_mode,
    )


if __name__ == "__main__":
    main()
