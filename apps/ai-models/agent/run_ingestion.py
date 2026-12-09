"""Milestone 2-6 ingestion runner: fetch, extract, chunk, summarize, and store in Neon."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import requests

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent.content_extractor as _content_extractor_mod
import agent.text_chunker as _text_chunker_mod
from agent.content_extractor import (
    ExtractionResult,
    extract_source,
    fetch_extractable_sources,
    is_already_extracted,
)
from agent.database.connection import get_connection, init_schema, load_env
from agent.database.content_store import (
    StoreSourceResult,
    fetch_storable_sources,
    store_source,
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
from agent.summarizer import (
    SourceSummaryResult,
    is_already_summarized,
    summarize_source,
)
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
from llm.config import LLMConfig, load_llm_config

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


def _load_local_source_candidates(
    stage: str,
    *,
    source_id: int | None,
    limit: int,
) -> list[dict]:
    """Build synthetic source records solely from local agent/storage/ artifacts (zero Neon access)."""
    import json
    import re

    records_by_id: dict[int, dict] = {}

    if stage == "extract":
        raw_dir = _content_extractor_mod.RAW_STORAGE_DIR
        pattern = re.compile(r"^source_(\d+)\.meta\.json$")
        if raw_dir.exists():
            for meta_path in sorted(raw_dir.glob("source_*.meta.json")):
                m = pattern.match(meta_path.name)
                if not m:
                    continue
                sid = int(m.group(1))
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                records_by_id[sid] = {
                    "id": sid,
                    "title": meta.get("title") or f"Source {sid}",
                    "url_or_path": meta.get("original_url") or meta.get("final_url") or "",
                    "source_type": meta.get("source_type") or "link",
                    "language": meta.get("language"),
                    "status": "processing",
                }
    elif stage == "chunk":
        ext_dir = _content_extractor_mod.EXTRACTED_STORAGE_DIR
        pattern = re.compile(r"^source_(\d+)\.meta\.json$")
        if ext_dir.exists():
            for meta_path in sorted(ext_dir.glob("source_*.meta.json")):
                m = pattern.match(meta_path.name)
                if not m:
                    continue
                sid = int(m.group(1))
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                records_by_id[sid] = {
                    "id": sid,
                    "title": meta.get("title") or f"Source {sid}",
                    "url_or_path": meta.get("original_url_or_path") or "",
                    "source_type": meta.get("source_type") or "link",
                    "language": meta.get("language"),
                    "status": "processing",
                }
    elif stage == "summarize":
        chunks_dir = _text_chunker_mod.CHUNKS_STORAGE_DIR
        pattern = re.compile(r"^source_(\d+)\.chunks\.json$")
        if chunks_dir.exists():
            for chunks_path in sorted(chunks_dir.glob("source_*.chunks.json")):
                m = pattern.match(chunks_path.name)
                if not m:
                    continue
                sid = int(m.group(1))
                payload = json.loads(chunks_path.read_text(encoding="utf-8"))
                src_meta = dict(payload.get("source") or {})
                records_by_id[sid] = {
                    "id": sid,
                    "title": src_meta.get("title") or f"Source {sid}",
                    "url_or_path": src_meta.get("original_url_or_path") or "",
                    "source_type": src_meta.get("source_type") or "link",
                    "language": src_meta.get("language"),
                    "status": "processing",
                }

    if source_id is not None:
        if source_id not in records_by_id:
            raise RuntimeError(
                f"Local artifacts for stage '{stage}' and source ID {source_id} were not found."
            )
        return [records_by_id[source_id]]

    return [records_by_id[sid] for sid in sorted(records_by_id)[:limit]]


def run_ingestion_batch(
    *,
    limit: int = 10,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_retries: int = DEFAULT_MAX_RETRIES,
    sync_mode: str | None = None,
    stage: str = "all",
    source_id: int | None = None,
    local_only: bool = False,
    force_extract: bool = False,
    force_chunk: bool = False,
    force_summarize: bool = False,
    force_store: bool = False,
    chunk_config: ChunkConfig | None = None,
    llm_config: LLMConfig | None = None,
    target_language: str | None = None,
) -> dict:
    """Run fetch, extract, chunk, summarize, and/or store stages against Neon (or local-only disk)."""
    log = configure_logging()
    effective_chunk_config = chunk_config or ChunkConfig()

    if local_only:
        if stage not in {"extract", "chunk", "summarize"}:
            raise ValueError(
                "--local-only is only supported with --stage extract, chunk, or summarize "
                "(not fetch, store, or all)."
            )
        if sync_mode is not None:
            raise ValueError("--sync-smoke and --sync-all cannot be used with --local-only.")

    print("=" * 48)
    print("       QUIZMENTOR AI - SOURCE INGESTION")
    print("=" * 48)
    print()

    if not local_only:
        load_env()
    log.info(
        "Starting QuizMentor AI ingestion batch (stage=%s, limit=%d, local_only=%s).",
        stage,
        limit,
        local_only,
    )

    fetch_results: list[ProcessResult] = []
    extract_results: list[ExtractionResult] = []
    chunk_results: list[ChunkSourceResult] = []
    summarize_results: list[SourceSummaryResult] = []
    store_results: list[StoreSourceResult] = []
    claimed_sources: list[dict] = []
    skipped_already_extracted = 0
    skipped_already_chunked = 0
    skipped_already_summarized = 0
    skipped_already_stored = 0
    all_rows: list[dict] = []

    def _select_processing_candidates(conn) -> list[dict]:
        if source_id is not None:
            all_current = list_sources(conn)
            matched = [r for r in all_current if int(r["id"]) == source_id]
            if not matched:
                raise RuntimeError(f"Source ID {source_id} not found in database.")
            return matched
        return fetch_extractable_sources(conn, limit=limit)

    def _run_stages(conn) -> None:
        nonlocal claimed_sources
        nonlocal skipped_already_extracted, skipped_already_chunked
        nonlocal skipped_already_summarized, skipped_already_stored
        nonlocal all_rows

        def _select_candidates() -> list[dict]:
            if conn is None:
                return _load_local_source_candidates(stage, source_id=source_id, limit=limit)
            return _select_processing_candidates(conn)

        if conn is not None:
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
            extract_candidates = _select_candidates()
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
            chunk_candidates = _select_candidates()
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

        if stage in {"summarize", "all"}:
            summarize_candidates = _select_candidates()
            log.info("Found %d processing source(s) to check for summarization.", len(summarize_candidates))
            print()

            effective_llm_config = llm_config or load_llm_config()
            for source in summarize_candidates:
                sid = int(source["id"])
                if not force_summarize and is_already_summarized(sid):
                    skipped_already_summarized += 1
                    log.info("Skipping source ID %s (%s): already summarized.", sid, source["title"])
                    continue

                sum_result = summarize_source(
                    source,
                    conn=conn,
                    llm_config=effective_llm_config,
                    target_language=target_language,
                    force_summarize=force_summarize,
                )
                summarize_results.append(sum_result)
                if sum_result.summary_status == "success" and sum_result.summaries_file_path:
                    print(
                        f"[SUCCESS] Summaries saved: {Path(sum_result.summaries_file_path).name} "
                        f"({sum_result.succeeded_chunks}/{sum_result.total_chunks} chunks)"
                    )
                else:
                    print(f"[ERROR] Failed summarize ID {sum_result.source_id}: {sum_result.error_message}")
                print()

        if stage in {"store", "all"}:
            if source_id is not None:
                store_candidates = _select_processing_candidates(conn)
            else:
                store_candidates = fetch_storable_sources(
                    conn,
                    limit=limit,
                    include_processed=force_store,
                )
            log.info("Found %d source(s) to check for database storage.", len(store_candidates))
            print()

            for source in store_candidates:
                st_result = store_source(conn, source, force_store=force_store)
                if st_result.skipped:
                    skipped_already_stored += 1
                    log.info("Skipping source ID %s (%s): already stored.", st_result.source_id, st_result.title)
                    continue
                store_results.append(st_result)
                if st_result.store_status == "success":
                    print(
                        f"[SUCCESS] Stored source ID {st_result.source_id}: "
                        f"chunks(+{st_result.chunks_inserted}/~{st_result.chunks_updated}), "
                        f"summaries(+{st_result.summaries_inserted}/~{st_result.summaries_updated})"
                    )
                else:
                    print(f"[ERROR] Failed store ID {st_result.source_id}: {st_result.error_message}")
                print()

        if conn is not None:
            all_rows = list_sources(conn)

    if local_only:
        log.info("Local-only mode active: skipping Neon PostgreSQL connection (zero DB reads/writes).")
        print("[LOCAL-ONLY] Skipping Neon connection; no database reads or writes will occur.\n")
        _run_stages(None)
    else:
        log.info("Connecting to Neon PostgreSQL...")
        with get_connection() as conn:
            init_schema(conn)
            print("[SUCCESS] Database connection established.\n")
            _run_stages(conn)

    fetch_succeeded = sum(1 for r in fetch_results if r.status == "processing")
    fetch_failed = sum(1 for r in fetch_results if r.status == "failed")
    extract_succeeded = sum(1 for r in extract_results if r.extraction_status == "success")
    extract_failed = sum(1 for r in extract_results if r.extraction_status == "failed")
    chunk_succeeded = sum(1 for r in chunk_results if r.chunk_status == "success")
    chunk_failed = sum(1 for r in chunk_results if r.chunk_status == "failed")
    summarize_succeeded = sum(1 for r in summarize_results if r.summary_status == "success")
    summarize_failed = sum(1 for r in summarize_results if r.summary_status != "success")
    store_succeeded = sum(1 for r in store_results if r.store_status == "success")
    store_failed = sum(1 for r in store_results if r.store_status == "failed")

    log.info(
        "Ingestion batch completed: fetched=%d/%d, extracted=%d/%d (skipped=%d), "
        "chunked=%d/%d (skipped=%d), summarized=%d/%d (skipped=%d), stored=%d/%d (skipped=%d)",
        fetch_succeeded,
        len(claimed_sources),
        extract_succeeded,
        len(extract_results),
        skipped_already_extracted,
        chunk_succeeded,
        len(chunk_results),
        skipped_already_chunked,
        summarize_succeeded,
        len(summarize_results),
        skipped_already_summarized,
        store_succeeded,
        len(store_results),
        skipped_already_stored,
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
    print(f"Summarization attempted: {len(summarize_results)} (skipped existing: {skipped_already_summarized})")
    print(f"Successfully summarized: {summarize_succeeded}")
    print(f"Summarization failed: {summarize_failed}")
    print(f"Storage attempted: {len(store_results)} (skipped existing: {skipped_already_stored})")
    print(f"Successfully stored: {store_succeeded}")
    print(f"Storage failed: {store_failed}")
    print()
    if local_only:
        print("Database status: Local-only mode (Neon PostgreSQL untouched).")
    else:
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
        "summarize_attempted": len(summarize_results),
        "summarize_succeeded": summarize_succeeded,
        "summarize_failed": summarize_failed,
        "summarize_skipped": skipped_already_summarized,
        "summarize_results": summarize_results,
        "store_attempted": len(store_results),
        "store_succeeded": store_succeeded,
        "store_failed": store_failed,
        "store_skipped": skipped_already_stored,
        "store_results": store_results,
        "all_rows": all_rows,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for Milestone 2-6 ingestion."""
    parser = argparse.ArgumentParser(
        description="QuizMentor AI — Fetcher, Extractor, Chunker, Summarizer & DB Store",
    )
    parser.add_argument(
        "--stage",
        choices=("all", "fetch", "extract", "chunk", "summarize", "store"),
        default="all",
        help="Pipeline stage(s) to run: 'fetch', 'extract', 'chunk', 'summarize', 'store', or 'all' (default: all).",
    )
    parser.add_argument(
        "--source-id",
        type=int,
        default=None,
        help="Optional specific source ID to process (used with extract/chunk/summarize/store).",
    )
    parser.add_argument(
        "--local-only",
        action="store_true",
        help="Run extract/chunk/summarize strictly from local storage files with zero Neon DB access.",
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
        "--force-summarize",
        action="store_true",
        help="Re-summarize all chunks even if summary JSON already exists.",
    )
    parser.add_argument(
        "--force-store",
        action="store_true",
        help="Re-upsert chunks and summaries into Neon even if already marked processed.",
    )
    parser.add_argument(
        "--llm-provider",
        type=str,
        default=None,
        help="Override LLM_PROVIDER for summarization ('gemini' or 'ollama').",
    )
    parser.add_argument(
        "--llm-model",
        type=str,
        default=None,
        help="Override configured LLM model (GEMINI_MODEL or OLLAMA_MODEL) for summarization.",
    )
    parser.add_argument(
        "--llm-timeout",
        type=float,
        default=None,
        help="Override LLM_TIMEOUT_SECONDS for summarization.",
    )
    parser.add_argument(
        "--summary-language",
        type=str,
        default=None,
        help="Override natural output language for summaries (default: source language or English).",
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
    llm_cfg = load_llm_config(
        provider=args.llm_provider,
        model=args.llm_model,
        timeout_seconds=args.llm_timeout,
    )
    run_ingestion_batch(
        limit=args.limit,
        timeout=args.timeout,
        max_bytes=args.max_bytes,
        max_retries=args.max_retries,
        sync_mode=sync_mode,
        stage=args.stage,
        source_id=args.source_id,
        local_only=args.local_only,
        force_extract=args.force_extract,
        force_chunk=args.force_chunk,
        force_summarize=args.force_summarize,
        force_store=args.force_store,
        chunk_config=chunk_config,
        llm_config=llm_cfg,
        target_language=args.summary_language,
    )


if __name__ == "__main__":
    main()
