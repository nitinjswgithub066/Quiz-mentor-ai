"""Milestone 6 database persistence layer for source chunks and LLM summaries."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from agent.source_fetcher import update_source_status
from agent.summarizer import SUMMARIES_STORAGE_DIR
from agent.text_chunker import CHUNKS_STORAGE_DIR

logger = logging.getLogger(__name__)


class ContentStorageError(Exception):
    """Raised when validating or persisting chunk/summary records fails."""


@dataclass(frozen=True)
class StoreSourceResult:
    """Structured outcome from storing one source's chunks and summaries."""

    source_id: int
    title: str
    chunks_inserted: int
    chunks_updated: int
    summaries_inserted: int
    summaries_updated: int
    skipped: bool
    store_status: str  # "success", "skipped", "failed"
    db_status: str
    error_message: str | None = None


def _validate_string_list(value: Any, field_name: str, chunk_index: int) -> list[str]:
    if not isinstance(value, list):
        raise ContentStorageError(
            f"Summary chunk {chunk_index} field '{field_name}' must be a list of strings."
        )
    cleaned: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ContentStorageError(
                f"Summary chunk {chunk_index} field '{field_name}' must contain only strings."
            )
        text = item.strip()
        if text:
            cleaned.append(text)
    return cleaned


def load_and_validate_source_artifacts(
    source_id: int,
    *,
    chunks_dir: Path | None = None,
    summaries_dir: Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Load and cross-validate chunk JSON and summary JSON for source_id."""
    eff_chunks_dir = chunks_dir or CHUNKS_STORAGE_DIR
    eff_summaries_dir = summaries_dir or SUMMARIES_STORAGE_DIR

    chunks_path = eff_chunks_dir / f"source_{source_id}.chunks.json"
    summaries_path = eff_summaries_dir / f"source_{source_id}.summaries.json"

    if not chunks_path.exists():
        raise ContentStorageError(f"Chunk JSON not found: {chunks_path}")
    if not summaries_path.exists():
        raise ContentStorageError(f"Summary JSON not found: {summaries_path}")

    try:
        chunks_payload = json.loads(chunks_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContentStorageError(f"Invalid chunk JSON '{chunks_path.name}': {exc}") from exc

    try:
        summaries_payload = json.loads(summaries_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContentStorageError(f"Invalid summary JSON '{summaries_path.name}': {exc}") from exc

    if not isinstance(chunks_payload, dict) or not isinstance(chunks_payload.get("chunks"), list):
        raise ContentStorageError(f"Malformed chunk JSON structure in '{chunks_path.name}'.")
    if not isinstance(summaries_payload, dict) or not isinstance(summaries_payload.get("summaries"), list):
        raise ContentStorageError(f"Malformed summary JSON structure in '{summaries_path.name}'.")

    chunks = list(chunks_payload["chunks"])
    summaries = list(summaries_payload["summaries"])
    if not chunks:
        raise ContentStorageError(f"Chunk JSON '{chunks_path.name}' contains zero chunks.")
    if not summaries:
        raise ContentStorageError(f"Summary JSON '{summaries_path.name}' contains zero summaries.")

    if summaries_payload.get("summary_status") != "success":
        raise ContentStorageError(
            f"Summary JSON '{summaries_path.name}' is not complete "
            f"(summary_status={summaries_payload.get('summary_status')!r})."
        )

    seen_chunk_indices: set[int] = set()
    for chunk in chunks:
        if not isinstance(chunk, dict):
            raise ContentStorageError("Each chunk entry must be a JSON object.")
        if int(chunk.get("source_id", -1)) != source_id:
            raise ContentStorageError(
                f"Chunk source_id mismatch: expected {source_id}, got {chunk.get('source_id')!r}."
            )
        idx = int(chunk["chunk_index"])
        if idx < 0 or idx in seen_chunk_indices:
            raise ContentStorageError(f"Invalid or duplicate chunk_index {idx} for source {source_id}.")
        seen_chunk_indices.add(idx)

        chunk_text = str(chunk.get("chunk_text") or "")
        if not chunk_text.strip():
            raise ContentStorageError(f"Chunk {idx} for source {source_id} has empty chunk_text.")
        start_off = int(chunk.get("start_offset", -1))
        end_off = int(chunk.get("end_offset", -1))
        if start_off < 0 or end_off < start_off:
            raise ContentStorageError(f"Chunk {idx} has invalid offsets ({start_off}, {end_off}).")

    seen_summary_indices: set[int] = set()
    for entry in summaries:
        if not isinstance(entry, dict):
            raise ContentStorageError("Each summary entry must be a JSON object.")
        if int(entry.get("source_id", -1)) != source_id:
            raise ContentStorageError(
                f"Summary source_id mismatch: expected {source_id}, got {entry.get('source_id')!r}."
            )
        idx = int(entry["chunk_index"])
        if idx in seen_summary_indices:
            raise ContentStorageError(f"Duplicate summary entry for chunk_index {idx}.")
        seen_summary_indices.add(idx)

        if entry.get("status") != "success":
            raise ContentStorageError(
                f"Summary for chunk {idx} has non-success status {entry.get('status')!r}."
            )
        summary_text = str(entry.get("summary") or "").strip()
        if not summary_text:
            raise ContentStorageError(f"Summary for chunk {idx} is empty.")
        _validate_string_list(entry.get("key_concepts"), "key_concepts", idx)
        _validate_string_list(entry.get("important_terms"), "important_terms", idx)

    if seen_chunk_indices != seen_summary_indices:
        missing = sorted(seen_chunk_indices - seen_summary_indices)
        extra = sorted(seen_summary_indices - seen_chunk_indices)
        raise ContentStorageError(
            f"Chunk/summary index mismatch for source {source_id}: missing={missing}, extra={extra}."
        )

    chunks.sort(key=lambda c: int(c["chunk_index"]))
    summaries.sort(key=lambda s: int(s["chunk_index"]))
    return chunks, summaries, {
        "chunks_meta": chunks_payload.get("source") or {},
        "summaries_meta": summaries_payload.get("source") or {},
        "llm_meta": summaries_payload.get("llm") or {},
    }


def ensure_source_exists(conn: psycopg.Connection, source_id: int) -> dict[str, Any]:
    """Verify source_id exists in public.sources and return its current record."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT id, title, status, processed_at
            FROM public.sources
            WHERE id = %s;
            """,
            (source_id,),
        )
        row = cur.fetchone()
    if row is None:
        raise ContentStorageError(f"Source ID {source_id} does not exist in public.sources.")
    return dict(row)


def is_already_stored(
    conn: psycopg.Connection,
    source_id: int,
    expected_chunk_count: int,
) -> bool:
    """Return True when source is 'processed' and DB chunk/summary counts match."""
    if expected_chunk_count <= 0:
        return False

    with conn.cursor() as cur:
        cur.execute(
            "SELECT status FROM public.sources WHERE id = %s;",
            (source_id,),
        )
        src_row = cur.fetchone()
        if src_row is None or src_row[0] != "processed":
            return False

        cur.execute(
            "SELECT COUNT(*) FROM public.source_chunks WHERE source_id = %s;",
            (source_id,),
        )
        chunk_count = int((cur.fetchone() or (0,))[0])

        cur.execute(
            """
            SELECT COUNT(*)
            FROM public.source_summaries
            WHERE source_id = %s AND summary_status = 'success';
            """,
            (source_id,),
        )
        summary_count = int((cur.fetchone() or (0,))[0])

    return chunk_count == expected_chunk_count and summary_count == expected_chunk_count


def upsert_source_chunks(
    cur: psycopg.Cursor,
    source_id: int,
    chunks: list[dict[str, Any]],
) -> tuple[dict[int, int], int, int]:
    """Bulk upsert chunks for one source and return ({chunk_index: chunk_id}, inserted, updated)."""
    sql = """
        INSERT INTO public.source_chunks (
            source_id,
            chunk_index,
            section_title,
            chunk_text,
            word_count,
            character_count,
            start_offset,
            end_offset,
            is_code,
            created_at,
            updated_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s::timestamptz, NOW()), NOW())
        ON CONFLICT (source_id, chunk_index) DO UPDATE
        SET section_title = EXCLUDED.section_title,
            chunk_text = EXCLUDED.chunk_text,
            word_count = EXCLUDED.word_count,
            character_count = EXCLUDED.character_count,
            start_offset = EXCLUDED.start_offset,
            end_offset = EXCLUDED.end_offset,
            is_code = EXCLUDED.is_code,
            updated_at = NOW()
        RETURNING id, chunk_index, (xmax = 0) AS inserted;
    """

    params_seq = [
        (
            source_id,
            int(c["chunk_index"]),
            c.get("section_title"),
            str(c["chunk_text"]),
            int(c["word_count"]),
            int(c["character_count"]),
            int(c["start_offset"]),
            int(c["end_offset"]),
            bool(c.get("is_code", False)),
            c.get("created_at"),
        )
        for c in chunks
    ]

    cur.executemany(sql, params_seq, returning=True)

    chunk_id_map: dict[int, int] = {}
    inserted_count = 0
    updated_count = 0

    while True:
        row = cur.fetchone()
        if row is not None:
            chunk_id, chunk_index, was_inserted = row
            chunk_id_map[int(chunk_index)] = int(chunk_id)
            if was_inserted:
                inserted_count += 1
            else:
                updated_count += 1
        if not cur.nextset():
            break

    if len(chunk_id_map) != len(chunks):
        raise ContentStorageError(
            f"Expected {len(chunks)} upserted chunk IDs for source {source_id}, got {len(chunk_id_map)}."
        )

    return chunk_id_map, inserted_count, updated_count


def upsert_source_summaries(
    cur: psycopg.Cursor,
    source_id: int,
    summaries: list[dict[str, Any]],
    chunk_id_map: dict[int, int],
) -> tuple[int, int]:
    """Bulk upsert summaries linked to chunk IDs and return (inserted, updated)."""
    sql = """
        INSERT INTO public.source_summaries (
            source_id,
            chunk_id,
            summary,
            key_concepts,
            important_terms,
            output_language,
            llm_provider,
            llm_model,
            summary_status,
            created_at,
            updated_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s::timestamptz, NOW()), NOW())
        ON CONFLICT (chunk_id) DO UPDATE
        SET source_id = EXCLUDED.source_id,
            summary = EXCLUDED.summary,
            key_concepts = EXCLUDED.key_concepts,
            important_terms = EXCLUDED.important_terms,
            output_language = EXCLUDED.output_language,
            llm_provider = EXCLUDED.llm_provider,
            llm_model = EXCLUDED.llm_model,
            summary_status = EXCLUDED.summary_status,
            updated_at = NOW()
        RETURNING id, (xmax = 0) AS inserted;
    """

    params_seq = []
    for entry in summaries:
        chunk_index = int(entry["chunk_index"])
        if chunk_index not in chunk_id_map:
            raise ContentStorageError(
                f"Cannot store summary for source {source_id} chunk {chunk_index}: missing chunk_id."
            )
        concepts = _validate_string_list(entry.get("key_concepts"), "key_concepts", chunk_index)
        terms = _validate_string_list(entry.get("important_terms"), "important_terms", chunk_index)
        params_seq.append(
            (
                source_id,
                chunk_id_map[chunk_index],
                str(entry["summary"]).strip(),
                Jsonb(concepts),
                Jsonb(terms),
                str(entry.get("language") or "English").strip() or "English",
                str(entry.get("provider") or "ollama").strip() or "ollama",
                str(entry.get("model") or "unknown").strip() or "unknown",
                str(entry.get("status") or "success").strip(),
                entry.get("created_at"),
            )
        )

    cur.executemany(sql, params_seq, returning=True)

    inserted_count = 0
    updated_count = 0
    processed_rows = 0

    while True:
        row = cur.fetchone()
        if row is not None:
            _summary_id, was_inserted = row
            processed_rows += 1
            if was_inserted:
                inserted_count += 1
            else:
                updated_count += 1
        if not cur.nextset():
            break

    if processed_rows != len(summaries):
        raise ContentStorageError(
            f"Expected {len(summaries)} upserted summary rows for source {source_id}, got {processed_rows}."
        )

    return inserted_count, updated_count


def fetch_storable_sources(
    conn: psycopg.Connection,
    *,
    limit: int = 10,
    include_processed: bool = False,
) -> list[dict[str, Any]]:
    """Query sources eligible for storage ('processing', or also 'processed' when forced)."""
    statuses = ("processing", "processed") if include_processed else ("processing",)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT id, title, url_or_path, source_type, language, status, added_at, processed_at, content_hash
            FROM public.sources
            WHERE status = ANY(%s)
            ORDER BY id ASC
            LIMIT %s;
            """,
            (list(statuses), limit),
        )
        return list(cur.fetchall())


def store_source(
    conn: psycopg.Connection,
    source_record: dict[str, Any],
    *,
    chunks_dir: Path | None = None,
    summaries_dir: Path | None = None,
    force_store: bool = False,
) -> StoreSourceResult:
    """Persist chunks and summaries for one source inside a single atomic DB transaction."""
    source_id = int(source_record["id"])
    title = str(source_record.get("title") or f"Source {source_id}")

    logger.info("Storing chunks and summaries for source ID: %s (%s)", source_id, title)

    source_exists = False
    try:
        existing_source = ensure_source_exists(conn, source_id)
        source_exists = True
        title = str(existing_source.get("title") or title)

        chunks, summaries, _meta = load_and_validate_source_artifacts(
            source_id,
            chunks_dir=chunks_dir,
            summaries_dir=summaries_dir,
        )

        if not force_store and is_already_stored(conn, source_id, len(chunks)):
            logger.info("Skipping source ID %s (%s): already stored and processed.", source_id, title)
            return StoreSourceResult(
                source_id=source_id,
                title=title,
                chunks_inserted=0,
                chunks_updated=0,
                summaries_inserted=0,
                summaries_updated=0,
                skipped=True,
                store_status="skipped",
                db_status="processed",
            )

        with conn.transaction():
            with conn.cursor() as cur:
                chunk_id_map, chunks_ins, chunks_upd = upsert_source_chunks(cur, source_id, chunks)
                summaries_ins, summaries_upd = upsert_source_summaries(
                    cur, source_id, summaries, chunk_id_map
                )
                cur.execute(
                    """
                    UPDATE public.sources
                    SET status = 'processed',
                        processed_at = COALESCE(processed_at, NOW()),
                        error_message = NULL
                    WHERE id = %s;
                    """,
                    (source_id,),
                )

        logger.info(
            "Stored source ID %s: chunks(inserted=%d, updated=%d), "
            "summaries(inserted=%d, updated=%d), status=processed",
            source_id,
            chunks_ins,
            chunks_upd,
            summaries_ins,
            summaries_upd,
        )
        return StoreSourceResult(
            source_id=source_id,
            title=title,
            chunks_inserted=chunks_ins,
            chunks_updated=chunks_upd,
            summaries_inserted=summaries_ins,
            summaries_updated=summaries_upd,
            skipped=False,
            store_status="success",
            db_status="processed",
        )
    except (ContentStorageError, psycopg.Error, ValueError, OSError) as exc:
        err_msg = str(exc)
        logger.error("Failed to store source ID %s (%s): %s", source_id, title, err_msg)
        if source_exists:
            try:
                update_source_status(conn, source_id, status="failed", error_message=err_msg)
            except Exception as db_exc:
                logger.error("Failed to record storage error for source ID %s: %s", source_id, db_exc)
        return StoreSourceResult(
            source_id=source_id,
            title=title,
            chunks_inserted=0,
            chunks_updated=0,
            summaries_inserted=0,
            summaries_updated=0,
            skipped=False,
            store_status="failed",
            db_status="failed" if source_exists else str(source_record.get("status") or "unknown"),
            error_message=err_msg,
        )
    except Exception as exc:
        err_msg = f"Unexpected database storage error: {exc}"
        logger.exception("Unexpected error storing source ID %s (%s)", source_id, title)
        if source_exists:
            try:
                update_source_status(conn, source_id, status="failed", error_message=err_msg)
            except Exception as db_exc:
                logger.error("Failed to record storage error for source ID %s: %s", source_id, db_exc)
        return StoreSourceResult(
            source_id=source_id,
            title=title,
            chunks_inserted=0,
            chunks_updated=0,
            summaries_inserted=0,
            summaries_updated=0,
            skipped=False,
            store_status="failed",
            db_status="failed" if source_exists else str(source_record.get("status") or "unknown"),
            error_message=err_msg,
        )
