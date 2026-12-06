"""Milestone 2 & 3 ingestion runner: fetch raw sources and extract clean text."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import requests

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.database.connection import get_connection, init_schema, load_env
from agent.extractor import (
    ExtractionResult,
    extract_source,
    fetch_extractable_sources,
    is_already_extracted,
)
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
    stage: str = "all",
    source_id: int | None = None,
    force_extract: bool = False,
) -> dict:
    """Run Milestone 2 (fetch) and/or Milestone 3 (extract) against Neon PostgreSQL."""
    log = configure_logging()

    print("=" * 48)
    print("       QUIZMENTOR AI - SOURCE INGESTION")
    print("=" * 48)
    print()

    load_env()
    log.info("Starting QuizMentor AI ingestion batch (stage=%s, limit=%d).", stage, limit)
    log.info("Connecting to Neon PostgreSQL...")

    fetch_results: list[ProcessResult] = []
    extract_results: list[ExtractionResult] = []
    claimed_sources: list[dict] = []
    extract_candidates: list[dict] = []
    skipped_already_extracted = 0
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

        if stage in {"fetch", "all"}:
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
                    fetch_results.append(result)
                    if result.status == "processing" and result.file_path:
                        print(
                            f"[SUCCESS] Raw file saved: {Path(result.file_path).name} "
                            f"(hash={result.content_hash})"
                        )
                    else:
                        print(f"[ERROR] Failed fetch ID {result.source_id}: {result.error_message}")
                    print()

        if stage in {"extract", "all"}:
            if source_id is not None:
                all_current = list_sources(conn)
                extract_candidates = [r for r in all_current if int(r["id"]) == source_id]
                if not extract_candidates:
                    raise RuntimeError(f"Source ID {source_id} not found in database.")
            else:
                extract_candidates = fetch_extractable_sources(conn, limit=limit)

            log.info("Found %d processing source(s) to check for extraction.", len(extract_candidates))
            print()

            for source in extract_candidates:
                sid = int(source["id"])
                if not force_extract and is_already_extracted(sid):
                    skipped_already_extracted += 1
                    log.info("Skipping source ID %s (%s): already extracted.", sid, source["title"])
                    continue

                ext_result = extract_source(source, conn=conn)
                extract_results.append(ext_result)
                if ext_result.extraction_status == "success" and ext_result.extracted_file_path:
                    print(
                        f"[SUCCESS] Extracted text saved: {Path(ext_result.extracted_file_path).name} "
                        f"({ext_result.character_count} chars)"
                    )
                else:
                    print(f"[ERROR] Failed extract ID {ext_result.source_id}: {ext_result.error_message}")
                print()

        all_rows = list_sources(conn)

    fetch_succeeded = sum(1 for r in fetch_results if r.status == "processing")
    fetch_failed = sum(1 for r in fetch_results if r.status == "failed")
    extract_succeeded = sum(1 for r in extract_results if r.extraction_status == "success")
    extract_failed = sum(1 for r in extract_results if r.extraction_status == "failed")

    log.info(
        "Ingestion batch completed: fetched=%d/%d, extracted=%d/%d, skipped_extracted=%d",
        fetch_succeeded,
        len(claimed_sources),
        extract_succeeded,
        len(extract_results),
        skipped_already_extracted,
    )

    print("=" * 48)
    print("                 INGESTION SUMMARY")
    print("=" * 48)
    print()
    print(f"Total pending sources claimed: {len(claimed_sources)}")
    print(f"Successfully fetched: {fetch_succeeded}")
    print(f"Fetch failed: {fetch_failed}")
    print(f"Extraction attempted: {len(extract_results)} (skipped existing: {skipped_already_extracted})")
    print(f"Successfully extracted: {extract_succeeded}")
    print(f"Extraction failed: {extract_failed}")
    print()
    print("Database status:")
    for row in all_rows:
        print(f"Source {row['id']} ({row['title']}): {row['status']}")
    print()
    print("=" * 48)

    return {
        "claimed": len(claimed_sources),
        "succeeded": fetch_succeeded,
        "failed": fetch_failed,
        "results": fetch_results,
        "extract_attempted": len(extract_results),
        "extract_succeeded": extract_succeeded,
        "extract_failed": extract_failed,
        "extract_skipped": skipped_already_extracted,
        "extract_results": extract_results,
        "all_rows": all_rows,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for Milestone 2 & 3 ingestion."""
    parser = argparse.ArgumentParser(
        description="QuizMentor AI — Source Fetcher & Content Extractor",
    )
    parser.add_argument(
        "--stage",
        choices=("all", "fetch", "extract"),
        default="all",
        help="Pipeline stage(s) to run: 'fetch', 'extract', or 'all' (default: all).",
    )
    parser.add_argument(
        "--source-id",
        type=int,
        default=None,
        help="Optional specific source ID to extract (used with --stage extract).",
    )
    parser.add_argument(
        "--force-extract",
        action="store_true",
        help="Re-extract even if extracted text already exists for a source.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum number of sources to claim/process per stage (default: 10).",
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
        help="Ensure the 3 smoke-test CSV sources are registered before running.",
    )
    sync_group.add_argument(
        "--sync-all",
        action="store_true",
        help="Ensure all CSV sources are registered (without duplicates) before running.",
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
        stage=args.stage,
        source_id=args.source_id,
        force_extract=args.force_extract,
    )


if __name__ == "__main__":
    main()
