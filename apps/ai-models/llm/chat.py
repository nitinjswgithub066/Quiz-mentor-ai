"""Grounded Update 2.0 Live AI Chat service using the provider-independent LLM interface."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from llm.base import BaseLLMProvider, LLMResponseError
from llm.config import LLMConfig, load_llm_config
from llm.factory import create_llm_provider
from llm.prompts import LIVE_CHAT_SYSTEM_PROMPT, build_live_chat_prompt


@dataclass(frozen=True)
class ChatContextChunk:
    """Bounded retrieved source snippet supplied to a live student chat request."""

    source_id: int
    title: str
    text: str
    section_title: str | None = None
    chunk_index: int | None = None


@dataclass(frozen=True)
class ChatTurn:
    """Single historical conversation turn ('user' or 'assistant')."""

    role: str
    content: str


@dataclass(frozen=True)
class LiveChatResponse:
    """Validated response payload returned to backend callers for live student chat."""

    answer: str
    provider: str
    model: str
    grounded_in_sources: bool
    source_ids: list[int] = field(default_factory=list)
    created_at: str = ""


def _prepare_chat_prompt(
    question: str,
    *,
    contexts: list[ChatContextChunk] | None,
    history: list[ChatTurn] | None,
    simplify: bool,
    max_context_chunks: int,
) -> tuple[str, list[int], bool]:
    if not isinstance(question, str) or not question.strip():
        raise ValueError("Student question must be non-empty.")
    if max_context_chunks <= 0:
        raise ValueError("max_context_chunks must be > 0.")

    bounded = list(contexts or [])[:max_context_chunks]
    ctx_dicts: list[dict[str, str]] = []
    source_ids: list[int] = []
    for ctx in bounded:
        if not ctx.text or not ctx.text.strip():
            continue
        ctx_dicts.append(
            {
                "source_id": str(ctx.source_id),
                "title": ctx.title,
                "section_title": ctx.section_title or "General",
                "text": ctx.text.strip(),
            }
        )
        if ctx.source_id not in source_ids:
            source_ids.append(ctx.source_id)

    history_dicts = [
        {"role": turn.role, "content": turn.content}
        for turn in (history or [])
        if turn.content and turn.content.strip()
    ]
    prompt = build_live_chat_prompt(
        question=question,
        retrieved_contexts=ctx_dicts,
        history=history_dicts,
        simplify=simplify,
    )
    return prompt, source_ids, bool(ctx_dicts)


def generate_chat_reply(
    question: str,
    *,
    contexts: list[ChatContextChunk] | None = None,
    history: list[ChatTurn] | None = None,
    simplify: bool = False,
    max_context_chunks: int = 5,
    provider: BaseLLMProvider | None = None,
    config: LLMConfig | None = None,
) -> LiveChatResponse:
    """Generate a validated, context-grounded educational reply for Update 2.0 Live AI Chat."""
    prompt, source_ids, grounded = _prepare_chat_prompt(
        question,
        contexts=contexts,
        history=history,
        simplify=simplify,
        max_context_chunks=max_context_chunks,
    )

    owns_provider = provider is None
    active_provider = provider or create_llm_provider(config or load_llm_config())
    try:
        answer = active_provider.generate(
            prompt,
            system_prompt=LIVE_CHAT_SYSTEM_PROMPT,
            format_json=False,
        )
        if not isinstance(answer, str) or not answer.strip():
            raise LLMResponseError("LLM returned an empty chat reply.")
        return LiveChatResponse(
            answer=answer.strip(),
            provider=active_provider.provider_name,
            model=active_provider.model_name,
            grounded_in_sources=grounded,
            source_ids=source_ids,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
    finally:
        if owns_provider and hasattr(active_provider, "close"):
            active_provider.close()  # type: ignore[attr-defined]


def stream_chat_reply(
    question: str,
    *,
    contexts: list[ChatContextChunk] | None = None,
    history: list[ChatTurn] | None = None,
    simplify: bool = False,
    max_context_chunks: int = 5,
    provider: BaseLLMProvider | None = None,
    config: LLMConfig | None = None,
) -> Iterator[dict[str, Any]]:
    """Stream context-grounded text deltas for Update 2.0 SSE/WebSocket delivery."""
    prompt, source_ids, grounded = _prepare_chat_prompt(
        question,
        contexts=contexts,
        history=history,
        simplify=simplify,
        max_context_chunks=max_context_chunks,
    )

    owns_provider = provider is None
    active_provider = provider or create_llm_provider(config or load_llm_config())
    try:
        chunks_emitted = False
        for delta in active_provider.stream_generate(
            prompt,
            system_prompt=LIVE_CHAT_SYSTEM_PROMPT,
            format_json=False,
        ):
            if delta:
                chunks_emitted = True
                yield {"event": "delta", "text": delta}
        if not chunks_emitted:
            raise LLMResponseError("LLM stream produced no chat content.")
        yield {
            "event": "done",
            "provider": active_provider.provider_name,
            "model": active_provider.model_name,
            "grounded_in_sources": grounded,
            "source_ids": source_ids,
        }
    finally:
        if owns_provider and hasattr(active_provider, "close"):
            active_provider.close()  # type: ignore[attr-defined]
