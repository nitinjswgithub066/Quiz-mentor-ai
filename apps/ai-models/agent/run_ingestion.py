"""Milestone 2, 3 & 4 ingestion runner: fetch raw sources, extract text, and chunk."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import requests

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.content_extractor import (
    ExtractionResult,
    extract_source,
    fetch_extractable_sources,
    is_already_extracted,
)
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
from agent.text_chunker import (
    DEFAULT_MAX_WORDS,
    DEFAULT_MIN_WORDS,
    DEFAULT_OVERLAP_WORDS,
    DEFAULT_TARGET_WORDS,
    ChunkConfig,
    ChunkSourceResult,
    chunk_source,
    is_already_chunked,
)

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
    force_chunk: bool = False,
    chunk_config: ChunkConfig | None = None,
) -> dict:
    """Run Milestone 2 (fetch), Milestone 3 (extract), and/or Milestone 4 (chunk) against Neon."""
    log = configure_logging()
    effective_chunk_config = chunk_config or ChunkConfig()

    print("=" * 48)
    print("       QUIZMENTOR AI - SOURCE INGESTION")
    print("=" * 48)
    print()

    load_env()
    log.info("Starting QuizMentor AI ingestion batch (stage=%s, limit=%d).", stage, limit)
    log.info("Connecting to Neon PostgreSQL...")

    fetch_results: list[ProcessResult] = []
    extract_results: list[ExtractionResult] = []
    chunk_results: list[ChunkSourceResult] = []
    claimed_sources: list[dict] = []
    skipped_already_extracted = 0
    skipped_already_chunked = 0
    all_rows: list[dict] = []

    def _select_processing_candidates(conn) -> list[dict]:
        if source_id is not None:
            all_current = list_sources(conn)
            matched = [r for r in all_current if int(r["id"]) == source_id]
            if not matched:
                raise RuntimeError(f"Source ID {source_id} not found in database.")
            return matched
        return fetch_extractable_sources(conn, limit=limit)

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
            extract_candidates = _select_processing_candidates(conn)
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

        if stage in {"chunk", "all"}:
            chunk_candidates = _select_processing_candidates(conn)
            log.info("Found %d processing source(s) to check for chunking.", len(chunk_candidates))
            print()

            for source in chunk_candidates:
                sid = int(source["id"])
                if not force_chunk and is_already_chunked(sid):
                    skipped_already_chunked += 1
                    log.info("Skipping source ID %s (%s): already chunked.", sid, source["title"])
                    continue

                chk_result = chunk_source(source, conn=conn, config=effective_chunk_config)
                chunk_results.append(chk_result)
                if chk_result.chunk_status == "success" and chk_result.chunks_file_path:
                    print(
                        f"[SUCCESS] Chunks saved: {Path(chk_result.chunks_file_path).name} "
                        f"({chk_result.chunk_count} chunks, {chk_result.total_words} words)"
                    )
                else:
                    print(f"[ERROR] Failed chunk ID {chk_result.source_id}: {chk_result.error_message}")
                print()

        all_rows = list_sources(conn)

    fetch_succeeded = sum(1 for r in fetch_results if r.status == "processing")
    fetch_failed = sum(1 for r in fetch_results if r.status == "failed")
    extract_succeeded = sum(1 for r in extract_results if r.extraction_status == "success")
    extract_failed = sum(1 for r in extract_results if r.extraction_status == "failed")
    chunk_succeeded = sum(1 for r in chunk_results if r.chunk_status == "success")
    chunk_failed = sum(1 for r in chunk_results if r.chunk_status == "failed")

    log.info(
        "Ingestion batch completed: fetched=%d/%d, extracted=%d/%d (skipped=%d), "
        "chunked=%d/%d (skipped=%d)",
        fetch_succeeded,
        len(claimed_sources),
        extract_succeeded,
        len(extract_results),
        skipped_already_extracted,
        chunk_succeeded,
        len(chunk_results),
        skipped_already_chunked,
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
    print(f"Chunking attempted: {len(chunk_results)} (skipped existing: {skipped_already_chunked})")
    print(f"Successfully chunked: {chunk_succeeded}")
    print(f"Chunking failed: {chunk_failed}")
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
        "chunk_attempted": len(chunk_results),
        "chunk_succeeded": chunk_succeeded,
        "chunk_failed": chunk_failed,
        "chunk_skipped": skipped_already_chunked,
        "chunk_results": chunk_results,
        "all_rows": all_rows,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for Milestone 2, 3 & 4 ingestion."""
    parser = argparse.ArgumentParser(
        description="QuizMentor AI — Source Fetcher, Content Extractor & Text Chunker",
    )
    parser.add_argument(
        "--stage",
        choices=("all", "fetch", "extract", "chunk"),
        default="all",
        help="Pipeline stage(s) to run: 'fetch', 'extract', 'chunk', or 'all' (default: all).",
    )
    parser.add_argument(
        "--source-id",
        type=int,
        default=None,
        help="Optional specific source ID to process (used with --stage extract or chunk).",
    )
    parser.add_argument(
        "--force-extract",
        action="store_true",
        help="Re-extract even if extracted text already exists for a source.",
    )
    parser.add_argument(
        "--force-chunk",
        action="store_true",
        help="Re-chunk even if chunk JSON already exists for a source.",
    )
    parser.add_argument(
        "--target-words",
        type=int,
        default=DEFAULT_TARGET_WORDS,
        help=f"Target words per chunk (default: {DEFAULT_TARGET_WORDS}).",
    )
    parser.add_argument(
        "--max-words",
        type=int,
        default=DEFAULT_MAX_WORDS,
        help=f"Maximum words per chunk (default: {DEFAULT_MAX_WORDS}).",
    )
    parser.add_argument(
        "--min-words",
        type=int,
        default=DEFAULT_MIN_WORDS,
        help=f"Minimum words before merging small adjacent sections (default: {DEFAULT_MIN_WORDS}).",
    )
    parser.add_argument(
        "--overlap-words",
        type=int,
        default=DEFAULT_OVERLAP_WORDS,
        help=f"Word overlap between consecutive chunks in large sections (default: {DEFAULT_OVERLAP_WORDS}).",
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
    chunk_config = ChunkConfig(
        target_words=args.target_words,
        max_words=args.max_words,
        min_words=args.min_words,
        overlap_words=args.overlap_words,
    )
    run_ingestion_batch(
        limit=args.limit,
        timeout=args.timeout,
        max_bytes=args.max_bytes,
        max_retries=args.max_retries,
        sync_mode=sync_mode,
        stage=args.stage,
        source_id=args.source_id,
        force_extract=args.force_extract,
        force_chunk=args.force_chunk,
        chunk_config=chunk_config,
    )


if __name__ == "__main__":
    main()
