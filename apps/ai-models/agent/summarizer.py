"""Milestone 5 Agent Summarizer: orchestrate chunk summarization via the llm module."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg

from agent.source_fetcher import _atomic_write_text, update_source_status
from agent.text_chunker import CHUNKS_STORAGE_DIR
from llm.base import BaseLLMProvider, LLMError
from llm.config import LLMConfig, load_llm_config
from llm.factory import create_llm_provider
from llm.summarizer import summarize_chunk

logger = logging.getLogger(__name__)

AGENT_DIR = Path(__file__).resolve().parent
SUMMARIES_STORAGE_DIR = AGENT_DIR / "storage" / "summaries"


class SummarizationError(Exception):
    """Raised when loading chunk JSON or persisting summary JSON fails."""


@dataclass(frozen=True)
class SourceSummaryResult:
    """Structured outcome from summarizing all chunks of a single source."""

    source_id: int
    title: str
    total_chunks: int
    succeeded_chunks: int
    failed_chunks: int
    skipped_chunks: int
    summaries_file_path: str | None
    summary_status: str  # "success", "partial_failure", "failed"
    db_status: str
    error_message: str | None = None


def _resolve_output_language(
    source_meta: dict[str, Any],
    source_record: dict[str, Any],
    target_language: str | None,
) -> str:
    """Resolve natural output language while preserving explicit source/env configuration."""
    configured = (
        target_language
        or source_meta.get("output_language")
        or source_meta.get("document_language")
        or source_record.get("output_language")
        or source_record.get("document_language")
        or os.getenv("SUMMARIZER_LANGUAGE")
    )
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    return "English"


def _load_chunks_payload(chunks_path: Path) -> dict[str, Any]:
    """Read and validate a source_<id>.chunks.json payload."""
    if not chunks_path.exists():
        raise SummarizationError(f"Chunks file not found: {chunks_path}")
    try:
        payload = json.loads(chunks_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SummarizationError(f"Unable to read chunks file '{chunks_path.name}': {exc}") from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("chunks"), list):
        raise SummarizationError(f"Invalid chunks JSON structure in '{chunks_path.name}'.")
    if not payload["chunks"]:
        raise SummarizationError(f"Chunks file '{chunks_path.name}' contains zero chunks.")
    return payload


def _load_existing_chunk_summaries(summaries_path: Path) -> dict[int, dict[str, Any]]:
    """Load previously succeeded per-chunk summary entries keyed by chunk_index."""
    if not summaries_path.exists():
        return {}
    try:
        data = json.loads(summaries_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}

    entries = data.get("summaries")
    if not isinstance(entries, list):
        return {}

    reusable: dict[int, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("status") == "success" and "chunk_index" in entry:
            reusable[int(entry["chunk_index"])] = entry
    return reusable


def is_already_summarized(
    source_id: int,
    *,
    chunks_dir: Path | None = None,
    summaries_dir: Path | None = None,
) -> bool:
    """Return True only when all current chunks already have successful summaries."""
    eff_chunks_dir = chunks_dir or CHUNKS_STORAGE_DIR
    eff_summaries_dir = summaries_dir or SUMMARIES_STORAGE_DIR

    chunks_path = eff_chunks_dir / f"source_{source_id}.chunks.json"
    summaries_path = eff_summaries_dir / f"source_{source_id}.summaries.json"
    if not chunks_path.exists() or not summaries_path.exists():
        return False

    try:
        chunks_data = json.loads(chunks_path.read_text(encoding="utf-8"))
        summaries_data = json.loads(summaries_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False

    total_chunks = int(chunks_data.get("chunk_count") or len(chunks_data.get("chunks") or []))
    if total_chunks <= 0:
        return False

    return (
        summaries_data.get("summary_status") == "success"
        and int(summaries_data.get("succeeded_chunks") or 0) == total_chunks
        and int(summaries_data.get("failed_chunks") or 0) == 0
    )


def save_summaries_json(
    source_meta: dict[str, Any],
    source_record: dict[str, Any],
    summaries: list[dict[str, Any]],
    *,
    chunks_file_path: Path,
    provider_name: str,
    model_name: str,
    output_language: str,
    summaries_dir: Path | None = None,
    created_at: str | None = None,
) -> Path:
    """Atomically write source_<id>.summaries.json into agent/storage/summaries/."""
    source_id = int(source_record["id"])
    target_dir = summaries_dir or SUMMARIES_STORAGE_DIR
    out_path = target_dir / f"source_{source_id}.summaries.json"
    timestamp = created_at or datetime.now(timezone.utc).isoformat()

    total = len(summaries)
    succeeded = sum(1 for s in summaries if s.get("status") == "success")
    failed = total - succeeded
    if total > 0 and failed == 0:
        overall_status = "success"
    elif succeeded > 0:
        overall_status = "partial_failure"
    else:
        overall_status = "failed"

    payload = {
        "source": {
            "source_id": source_id,
            "title": str(source_record.get("title") or source_meta.get("title") or f"Source {source_id}"),
            "extracted_title": source_meta.get("extracted_title"),
            "original_url_or_path": str(
                source_meta.get("original_url_or_path")
                or source_record.get("url_or_path")
                or ""
            ),
            "source_type": str(
                source_meta.get("source_type")
                or source_record.get("source_type")
                or ""
            ),
            "programming_language": source_meta.get("language") or source_record.get("language"),
            "language": output_language,
            "chunks_file_path": str(chunks_file_path),
        },
        "llm": {
            "provider": provider_name,
            "model": model_name,
        },
        "total_chunks": total,
        "succeeded_chunks": succeeded,
        "failed_chunks": failed,
        "summary_status": overall_status,
        "created_at": timestamp,
        "summaries": summaries,
    }

    _atomic_write_text(out_path, json.dumps(payload, indent=2, ensure_ascii=False))
    return out_path


def summarize_source(
    source_record: dict[str, Any],
    *,
    conn: psycopg.Connection | None = None,
    chunks_dir: Path | None = None,
    summaries_dir: Path | None = None,
    provider: BaseLLMProvider | None = None,
    llm_config: LLMConfig | None = None,
    target_language: str | None = None,
    force_summarize: bool = False,
    created_at: str | None = None,
) -> SourceSummaryResult:
    """Summarize all eligible chunks for one source via the llm module."""
    source_id = int(source_record["id"])
    title = str(source_record.get("title") or f"Source {source_id}")
    eff_chunks_dir = chunks_dir or CHUNKS_STORAGE_DIR
    eff_summaries_dir = summaries_dir or SUMMARIES_STORAGE_DIR

    logger.info("Summarizing source ID: %s (%s)", source_id, title)

    owns_provider = provider is None
    active_provider: BaseLLMProvider | None = provider

    try:
        chunks_path = eff_chunks_dir / f"source_{source_id}.chunks.json"
        chunks_payload = _load_chunks_payload(chunks_path)
        source_meta = dict(chunks_payload.get("source") or {})
        chunks = list(chunks_payload["chunks"])
        output_language = _resolve_output_language(source_meta, source_record, target_language)

        summaries_path = eff_summaries_dir / f"source_{source_id}.summaries.json"
        reusable = {} if force_summarize else _load_existing_chunk_summaries(summaries_path)

        if active_provider is None:
            cfg = llm_config or load_llm_config()
            active_provider = create_llm_provider(cfg)

        chunk_entries: list[dict[str, Any]] = []
        skipped_chunks = 0
        timestamp = created_at or datetime.now(timezone.utc).isoformat()

        for chunk in chunks:
            chunk_index = int(chunk["chunk_index"])
            if chunk_index in reusable:
                skipped_chunks += 1
                chunk_entries.append(reusable[chunk_index])
                continue

            chunk_with_context = {
                **chunk,
                "source_id": int(chunk.get("source_id", source_id)),
                "document_language": output_language,
            }

            try:
                summary_res = summarize_chunk(
                    chunk_with_context,
                    provider=active_provider,
                    source_title=str(source_meta.get("extracted_title") or title),
                    target_language=output_language,
                    created_at=created_at,
                )
                entry = summary_res.to_dict()
                entry["section_title"] = chunk.get("section_title")
                chunk_entries.append(entry)
            except (LLMError, ValueError) as exc:
                err_msg = str(exc)
                logger.error(
                    "Failed summarizing source ID %s chunk %s: %s",
                    source_id,
                    chunk_index,
                    err_msg,
                )
                chunk_entries.append(
                    {
                        "source_id": source_id,
                        "chunk_index": chunk_index,
                        "section_title": chunk.get("section_title"),
                        "summary": "",
                        "key_concepts": [],
                        "important_terms": [],
                        "language": output_language,
                        "status": "failed",
                        "provider": active_provider.provider_name,
                        "model": active_provider.model_name,
                        "created_at": timestamp,
                        "error_message": err_msg,
                    }
                )

        chunk_entries.sort(key=lambda item: int(item["chunk_index"]))
        out_path = save_summaries_json(
            source_meta=source_meta,
            source_record=source_record,
            summaries=chunk_entries,
            chunks_file_path=chunks_path,
            provider_name=active_provider.provider_name,
            model_name=active_provider.model_name,
            output_language=output_language,
            summaries_dir=eff_summaries_dir,
            created_at=created_at,
        )

        total_chunks = len(chunk_entries)
        succeeded_chunks = sum(1 for e in chunk_entries if e.get("status") == "success")
        failed_chunks = total_chunks - succeeded_chunks

        if failed_chunks == 0 and succeeded_chunks > 0:
            summary_status = "success"
            db_status = "processing"
            err_msg = None
            if conn is not None:
                update_source_status(conn, source_id, status="processing", error_message=None)
            logger.info(
                "Summaries saved: %s (chunks=%d, skipped=%d)",
                out_path,
                succeeded_chunks,
                skipped_chunks,
            )
        else:
            summary_status = "partial_failure" if succeeded_chunks > 0 else "failed"
            db_status = "failed"
            first_err = next(
                (e.get("error_message") for e in chunk_entries if e.get("status") == "failed"),
                "Chunk summarization failed.",
            )
            err_msg = (
                f"Summarization incomplete ({succeeded_chunks}/{total_chunks} succeeded): {first_err}"
            )
            if conn is not None:
                update_source_status(conn, source_id, status="failed", error_message=err_msg)
            logger.error(
                "Summarization failed/partial for source ID %s: %s",
                source_id,
                err_msg,
            )

        return SourceSummaryResult(
            source_id=source_id,
            title=title,
            total_chunks=total_chunks,
            succeeded_chunks=succeeded_chunks,
            failed_chunks=failed_chunks,
            skipped_chunks=skipped_chunks,
            summaries_file_path=str(out_path),
            summary_status=summary_status,
            db_status=db_status,
            error_message=err_msg,
        )
    except (SummarizationError, ValueError, OSError) as exc:
        err_msg = str(exc)
        logger.error("Failed to summarize source ID: %s (%s)", source_id, title)
        logger.error("%s", err_msg)
        if conn is not None:
            try:
                update_source_status(conn, source_id, status="failed", error_message=err_msg)
            except Exception as db_exc:
                logger.error("Failed to record summarization error for source ID %s: %s", source_id, db_exc)
        return SourceSummaryResult(
            source_id=source_id,
            title=title,
            total_chunks=0,
            succeeded_chunks=0,
            failed_chunks=0,
            skipped_chunks=0,
            summaries_file_path=None,
            summary_status="failed",
            db_status="failed",
            error_message=err_msg,
        )
    except Exception as exc:
        err_msg = f"Unexpected summarization error: {exc}"
        logger.exception("Unexpected error summarizing source ID: %s (%s)", source_id, title)
        if conn is not None:
            try:
                update_source_status(conn, source_id, status="failed", error_message=err_msg)
            except Exception as db_exc:
                logger.error("Failed to record summarization error for source ID %s: %s", source_id, db_exc)
        return SourceSummaryResult(
            source_id=source_id,
            title=title,
            total_chunks=0,
            succeeded_chunks=0,
            failed_chunks=0,
            skipped_chunks=0,
            summaries_file_path=None,
            summary_status="failed",
            db_status="failed",
            error_message=err_msg,
        )
    finally:
        if owns_provider and active_provider is not None and hasattr(active_provider, "close"):
            active_provider.close()  # type: ignore[attr-defined]
