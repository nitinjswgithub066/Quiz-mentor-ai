"""Chunk-level summarization service using the provider-independent LLM interface."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from llm.base import BaseLLMProvider, LLMResponseError
from llm.config import LLMConfig, load_llm_config
from llm.factory import create_llm_provider
from llm.prompts import SUMMARIZATION_SYSTEM_PROMPT, build_chunk_summary_prompt

JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class ChunkSummaryResult:
    """Validated structured summary output for one text chunk."""

    source_id: int
    chunk_index: int
    summary: str
    key_concepts: list[str]
    important_terms: list[str]
    language: str
    status: str
    provider: str
    model: str
    created_at: str
    error_message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize summary result to a JSON-compatible dictionary."""
        return asdict(self)


def _clean_string_list(value: Any, field_name: str) -> list[str]:
    """Validate and deduplicate a list of non-empty strings."""
    if not isinstance(value, list):
        raise LLMResponseError(f"Field '{field_name}' must be a list of strings.")

    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise LLMResponseError(f"Field '{field_name}' must contain only strings.")
        text = item.strip()
        if not text:
            continue
        key = text.lower()
        if key not in seen:
            seen.add(key)
            cleaned.append(text)
    return cleaned


def parse_and_validate_summary_payload(raw_text: str) -> dict[str, Any]:
    """Parse and validate structured JSON returned by an LLM provider."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise LLMResponseError("Model returned empty summary output.")

    candidate = raw_text.strip()
    fence_match = JSON_FENCE_RE.match(candidate)
    if fence_match:
        candidate = fence_match.group(1).strip()

    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise LLMResponseError(f"Model summary output is not valid JSON: {exc}") from exc

    if not isinstance(parsed, dict):
        raise LLMResponseError("Model summary output must be a JSON object.")

    summary = parsed.get("summary")
    if not isinstance(summary, str) or len(summary.strip()) < 10:
        raise LLMResponseError("Field 'summary' must be a non-empty descriptive string.")

    key_concepts = _clean_string_list(parsed.get("key_concepts"), "key_concepts")
    important_terms = _clean_string_list(parsed.get("important_terms"), "important_terms")

    if not key_concepts and not important_terms:
        raise LLMResponseError(
            "Model summary output must include at least one key concept or important term."
        )

    return {
        "summary": summary.strip(),
        "key_concepts": key_concepts,
        "important_terms": important_terms,
    }


def summarize_chunk(
    chunk_payload: dict[str, Any],
    *,
    provider: BaseLLMProvider | None = None,
    config: LLMConfig | None = None,
    source_title: str | None = None,
    target_language: str | None = None,
    created_at: str | None = None,
) -> ChunkSummaryResult:
    """Summarize one chunk dictionary using the configured or injected LLM provider."""
    if not isinstance(chunk_payload, dict):
        raise ValueError("chunk_payload must be a dictionary.")

    source_id = int(chunk_payload["source_id"])
    chunk_index = int(chunk_payload["chunk_index"])
    chunk_text = str(chunk_payload.get("chunk_text") or "")
    if not chunk_text.strip():
        raise LLMResponseError(
            f"Cannot summarize empty chunk (source_id={source_id}, chunk_index={chunk_index})."
        )

    resolved_language = str(
        target_language
        or chunk_payload.get("output_language")
        or chunk_payload.get("document_language")
        or "English"
    ).strip() or "English"

    section_title = chunk_payload.get("section_title")
    is_code = bool(chunk_payload.get("is_code", False))

    prompt = build_chunk_summary_prompt(
        chunk_text=chunk_text,
        source_title=source_title,
        section_title=str(section_title) if section_title else None,
        target_language=resolved_language,
        is_code=is_code,
    )

    owns_provider = provider is None
    active_provider = provider or create_llm_provider(config or load_llm_config())
    timestamp = created_at or datetime.now(timezone.utc).isoformat()

    try:
        raw_output = active_provider.generate(
            prompt,
            system_prompt=SUMMARIZATION_SYSTEM_PROMPT,
            format_json=True,
        )
        validated = parse_and_validate_summary_payload(raw_output)
        return ChunkSummaryResult(
            source_id=source_id,
            chunk_index=chunk_index,
            summary=validated["summary"],
            key_concepts=validated["key_concepts"],
            important_terms=validated["important_terms"],
            language=resolved_language,
            status="success",
            provider=active_provider.provider_name,
            model=active_provider.model_name,
            created_at=timestamp,
            error_message=None,
        )
    finally:
        if owns_provider and hasattr(active_provider, "close"):
            active_provider.close()  # type: ignore[attr-defined]
