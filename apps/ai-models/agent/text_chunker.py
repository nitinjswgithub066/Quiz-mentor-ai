"""Milestone 4 Text Chunker: split extracted educational text into contextual chunks."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg

from agent.content_extractor import EXTRACTED_STORAGE_DIR
from agent.source_fetcher import _atomic_write_text, update_source_status

logger = logging.getLogger(__name__)

AGENT_DIR = Path(__file__).resolve().parent
CHUNKS_STORAGE_DIR = AGENT_DIR / "storage" / "chunks"

DEFAULT_TARGET_WORDS = 800
DEFAULT_MAX_WORDS = 1000
DEFAULT_MIN_WORDS = 100
DEFAULT_OVERLAP_WORDS = 100

HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
SENTENCE_SPLIT_RE = re.compile(r'(?<=[.!?])\s+(?=[A-Z0-9"\'`(\[])')
FALLBACK_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
WORD_RE = re.compile(r"\S+")


class ChunkingError(Exception):
    """Raised when loading, splitting, or saving extracted text chunks fails."""


@dataclass(frozen=True)
class ChunkConfig:
    """Configurable word-based hierarchical chunking settings (0-based chunk indexing)."""

    target_words: int = DEFAULT_TARGET_WORDS
    max_words: int = DEFAULT_MAX_WORDS
    min_words: int = DEFAULT_MIN_WORDS
    overlap_words: int = DEFAULT_OVERLAP_WORDS

    def __post_init__(self) -> None:
        if self.target_words < 1:
            raise ValueError("target_words must be >= 1.")
        if self.max_words < self.target_words:
            raise ValueError("max_words must be >= target_words.")
        if self.min_words < 0:
            raise ValueError("min_words must be >= 0.")
        if self.overlap_words < 0:
            raise ValueError("overlap_words must be >= 0.")
        if self.target_words == 1 and self.overlap_words > 0:
            raise ValueError("overlap_words must be 0 when target_words == 1.")
        if self.target_words > 1 and self.overlap_words >= self.target_words:
            raise ValueError("overlap_words must be < target_words to guarantee forward progress.")

    def to_dict(self) -> dict[str, Any]:
        """Return dictionary representation including indexing convention."""
        return {
            **asdict(self),
            "indexing": "0-based",
        }


@dataclass(frozen=True)
class TextChunk:
    """Single contextual educational text chunk with exact offsets into extracted text."""

    source_id: int
    chunk_index: int
    chunk_text: str
    section_title: str | None
    word_count: int
    character_count: int
    start_offset: int
    end_offset: int
    is_code: bool
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize chunk metadata and text to a JSON-compatible dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class ChunkSourceResult:
    """Structured outcome from chunking a single source."""

    source_id: int
    title: str
    chunk_count: int
    total_words: int
    chunks_file_path: str | None
    chunk_status: str
    db_status: str
    error_message: str | None = None


@dataclass(frozen=True)
class _Span:
    start: int
    end: int
    kind: str  # "heading", "paragraph", "code"
    section_title: str | None
    is_code: bool
    word_count: int


@dataclass
class _Section:
    title: str | None
    units: list[_Span]

    @property
    def word_count(self) -> int:
        return sum(u.word_count for u in self.units)


def count_words(text: str) -> int:
    """Count whitespace-separated tokens in text."""
    return len(text.split())


def _trim_span(text: str, start: int, end: int) -> tuple[int, int]:
    """Trim leading/trailing whitespace from [start, end) while keeping exact offsets."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def _split_by_words(
    text: str,
    start: int,
    end: int,
    max_words: int,
    *,
    kind: str,
    section_title: str | None,
    is_code: bool,
) -> list[_Span]:
    """Split a large span along word boundaries without exceeding max_words."""
    token_spans = [(start + m.start(), start + m.end()) for m in WORD_RE.finditer(text[start:end])]
    if not token_spans:
        return []

    pieces: list[_Span] = []
    for idx in range(0, len(token_spans), max_words):
        group = token_spans[idx : idx + max_words]
        p_start, p_end = _trim_span(text, group[0][0], group[-1][1])
        if p_start < p_end:
            pieces.append(
                _Span(
                    start=p_start,
                    end=p_end,
                    kind=kind,
                    section_title=section_title,
                    is_code=is_code,
                    word_count=len(group),
                )
            )
    return pieces


def _split_oversized_code(
    text: str,
    span: _Span,
    max_words: int,
    target_words: int | None = None,
) -> list[_Span]:
    """Keep code intact when <= max_words; otherwise split cleanly along line boundaries."""
    if span.word_count <= max_words:
        return [span]
    piece_limit = target_words or max_words

    lines = text[span.start : span.end].splitlines(keepends=True)
    pieces: list[_Span] = []
    pos = span.start
    cur_start: int | None = None
    cur_end = span.start
    cur_words = 0

    for line in lines:
        line_start = pos
        line_end = pos + len(line)
        pos = line_end
        line_words = count_words(line)

        if line_words > piece_limit:
            if cur_start is not None:
                t_start, t_end = _trim_span(text, cur_start, cur_end)
                if t_start < t_end:
                    pieces.append(
                        _Span(
                            start=t_start,
                            end=t_end,
                            kind="code",
                            section_title=span.section_title,
                            is_code=True,
                            word_count=count_words(text[t_start:t_end]),
                        )
                    )
                cur_start = None
                cur_words = 0
            pieces.extend(
                _split_by_words(
                    text,
                    line_start,
                    line_end,
                    piece_limit,
                    kind="code",
                    section_title=span.section_title,
                    is_code=True,
                )
            )
            continue

        if cur_start is None:
            cur_start = line_start
            cur_end = line_end
            cur_words = line_words
        elif cur_words + line_words <= piece_limit:
            cur_end = line_end
            cur_words += line_words
        else:
            t_start, t_end = _trim_span(text, cur_start, cur_end)
            if t_start < t_end:
                pieces.append(
                    _Span(
                        start=t_start,
                        end=t_end,
                        kind="code",
                        section_title=span.section_title,
                        is_code=True,
                        word_count=count_words(text[t_start:t_end]),
                    )
                )
            cur_start = line_start
            cur_end = line_end
            cur_words = line_words

    if cur_start is not None:
        t_start, t_end = _trim_span(text, cur_start, cur_end)
        if t_start < t_end:
            pieces.append(
                _Span(
                    start=t_start,
                    end=t_end,
                    kind="code",
                    section_title=span.section_title,
                    is_code=True,
                    word_count=count_words(text[t_start:t_end]),
                )
            )

    return pieces


def _split_oversized_paragraph(
    text: str,
    span: _Span,
    max_words: int,
    target_words: int | None = None,
) -> list[_Span]:
    """Split an oversized prose paragraph along sentence boundaries, falling back to words."""
    if span.word_count <= max_words:
        return [span]
    piece_limit = target_words or max_words

    sub = text[span.start : span.end]
    boundaries = [m.end() for m in SENTENCE_SPLIT_RE.finditer(sub)]
    if not boundaries:
        boundaries = [m.end() for m in FALLBACK_SENTENCE_SPLIT_RE.finditer(sub)]

    raw_sentences: list[tuple[int, int]] = []
    prev = 0
    for b in boundaries:
        s_start, s_end = _trim_span(text, span.start + prev, span.start + b)
        if s_start < s_end:
            raw_sentences.append((s_start, s_end))
        prev = b
    s_start, s_end = _trim_span(text, span.start + prev, span.end)
    if s_start < s_end:
        raw_sentences.append((s_start, s_end))

    if len(raw_sentences) <= 1:
        return _split_by_words(
            text,
            span.start,
            span.end,
            piece_limit,
            kind="paragraph",
            section_title=span.section_title,
            is_code=False,
        )

    pieces: list[_Span] = []
    cur_start: int | None = None
    cur_end = span.start
    cur_words = 0

    for sent_start, sent_end in raw_sentences:
        sent_words = count_words(text[sent_start:sent_end])
        if sent_words > piece_limit:
            if cur_start is not None:
                t_start, t_end = _trim_span(text, cur_start, cur_end)
                if t_start < t_end:
                    pieces.append(
                        _Span(
                            start=t_start,
                            end=t_end,
                            kind="paragraph",
                            section_title=span.section_title,
                            is_code=False,
                            word_count=count_words(text[t_start:t_end]),
                        )
                    )
                cur_start = None
                cur_words = 0
            pieces.extend(
                _split_by_words(
                    text,
                    sent_start,
                    sent_end,
                    piece_limit,
                    kind="paragraph",
                    section_title=span.section_title,
                    is_code=False,
                )
            )
            continue

        if cur_start is None:
            cur_start = sent_start
            cur_end = sent_end
            cur_words = sent_words
        elif cur_words + sent_words <= piece_limit:
            cur_end = sent_end
            cur_words += sent_words
        else:
            t_start, t_end = _trim_span(text, cur_start, cur_end)
            if t_start < t_end:
                pieces.append(
                    _Span(
                        start=t_start,
                        end=t_end,
                        kind="paragraph",
                        section_title=span.section_title,
                        is_code=False,
                        word_count=count_words(text[t_start:t_end]),
                    )
                )
            cur_start = sent_start
            cur_end = sent_end
            cur_words = sent_words

    if cur_start is not None:
        t_start, t_end = _trim_span(text, cur_start, cur_end)
        if t_start < t_end:
            pieces.append(
                _Span(
                    start=t_start,
                    end=t_end,
                    kind="paragraph",
                    section_title=span.section_title,
                    is_code=False,
                    word_count=count_words(text[t_start:t_end]),
                )
            )

    return pieces


def _parse_document_spans(text: str, default_title: str | None) -> list[_Span]:
    """Parse extracted text into heading, code-block, and paragraph spans with exact offsets."""
    lines = text.splitlines(keepends=True)
    spans: list[_Span] = []
    pos = 0
    idx = 0
    current_section = default_title

    while idx < len(lines):
        line = lines[idx]
        line_start = pos
        line_len = len(line)

        if not line.strip():
            pos += line_len
            idx += 1
            continue

        fence_match = FENCE_RE.match(line)
        if fence_match:
            fence_token = fence_match.group(1)
            fence_char = fence_token[0]
            fence_len = len(fence_token)
            block_start = line_start
            pos += line_len
            idx += 1

            while idx < len(lines):
                cur_line = lines[idx]
                pos += len(cur_line)
                idx += 1
                stripped = cur_line.strip()
                if stripped.startswith(fence_char * fence_len) and set(stripped) == {fence_char}:
                    break

            t_start, t_end = _trim_span(text, block_start, pos)
            if t_start < t_end:
                spans.append(
                    _Span(
                        start=t_start,
                        end=t_end,
                        kind="code",
                        section_title=current_section,
                        is_code=True,
                        word_count=count_words(text[t_start:t_end]),
                    )
                )
            continue

        heading_match = HEADING_RE.match(line.rstrip("\r\n"))
        if heading_match:
            heading_text = heading_match.group(2).strip()
            current_section = heading_text or current_section
            t_start, t_end = _trim_span(text, line_start, line_start + line_len)
            pos += line_len
            idx += 1
            if t_start < t_end:
                spans.append(
                    _Span(
                        start=t_start,
                        end=t_end,
                        kind="heading",
                        section_title=current_section,
                        is_code=False,
                        word_count=count_words(text[t_start:t_end]),
                    )
                )
            continue

        para_start = line_start
        while idx < len(lines):
            cur_line = lines[idx]
            if not cur_line.strip():
                break
            if FENCE_RE.match(cur_line) or HEADING_RE.match(cur_line.rstrip("\r\n")):
                break
            pos += len(cur_line)
            idx += 1

        t_start, t_end = _trim_span(text, para_start, pos)
        if t_start < t_end:
            spans.append(
                _Span(
                    start=t_start,
                    end=t_end,
                    kind="paragraph",
                    section_title=current_section,
                    is_code=False,
                    word_count=count_words(text[t_start:t_end]),
                )
            )

    return spans


def _build_sections(
    text: str,
    spans: list[_Span],
    default_title: str | None,
    max_words: int,
    target_words: int,
) -> list[_Section]:
    """Group spans into heading-scoped sections and split any oversized units."""
    sections: list[_Section] = []
    current = _Section(title=default_title, units=[])

    for span in spans:
        if span.kind == "heading":
            # Only start a new section when the current one already holds non-heading body content.
            has_body = any(u.kind != "heading" for u in current.units)
            if has_body:
                sections.append(current)
                current = _Section(title=span.section_title, units=[span])
            else:
                current.title = span.section_title or current.title
                current.units.append(span)
            continue

        if span.kind == "code":
            expanded = _split_oversized_code(text, span, max_words, target_words=target_words)
        else:
            expanded = _split_oversized_paragraph(text, span, max_words, target_words=target_words)

        current.units.extend(expanded)

    if current.units:
        sections.append(current)

    return sections


def _compute_overlap_span(
    text: str,
    prev_units: list[_Span],
    next_unit: _Span,
    config: ChunkConfig,
) -> _Span | None:
    """Create a contiguous trailing overlap span from prev_units before next_unit."""
    if config.overlap_words <= 0 or next_unit.is_code:
        return None

    overlap_budget = min(config.overlap_words, max(0, config.max_words - next_unit.word_count))
    if overlap_budget <= 0:
        return None

    last_unit = prev_units[-1]
    if last_unit.is_code or last_unit.kind == "heading":
        return None

    # Do not overlap the entire previous chunk when it only had a single non-heading unit
    non_heading_prev = [u for u in prev_units if u.kind != "heading"]
    if len(non_heading_prev) == 1 and last_unit.word_count <= overlap_budget:
        return None

    chosen_start = last_unit.end
    collected_words = 0

    for unit in reversed(non_heading_prev):
        if unit.is_code:
            break
        if collected_words + unit.word_count <= overlap_budget:
            # Never start overlap at the exact start of the previous single-unit chunk
            if unit is non_heading_prev[0] and len(non_heading_prev) == 1:
                break
            chosen_start = unit.start
            collected_words += unit.word_count
        else:
            remaining = overlap_budget - collected_words
            if remaining > 0:
                token_spans = [
                    (unit.start + m.start(), unit.start + m.end())
                    for m in WORD_RE.finditer(text[unit.start : unit.end])
                ]
                if len(token_spans) > remaining:
                    chosen_start = token_spans[-remaining][0]
                    collected_words += remaining
                elif unit is not non_heading_prev[0]:
                    chosen_start = unit.start
                    collected_words += len(token_spans)
            break

    if chosen_start >= last_unit.end or chosen_start <= prev_units[0].start:
        return None

    t_start, t_end = _trim_span(text, chosen_start, last_unit.end)
    if t_start >= t_end:
        return None

    return _Span(
        start=t_start,
        end=t_end,
        kind="paragraph",
        section_title=last_unit.section_title,
        is_code=False,
        word_count=count_words(text[t_start:t_end]),
    )


def chunk_text_content(
    text: str,
    source_id: int,
    *,
    default_title: str | None = None,
    config: ChunkConfig | None = None,
    created_at: str | None = None,
) -> list[TextChunk]:
    """Split extracted text deterministically into contextual, non-empty chunks."""
    if not text or not text.strip():
        raise ChunkingError(f"Extracted content for source ID {source_id} is empty.")

    cfg = config or ChunkConfig()
    timestamp = created_at or datetime.now(timezone.utc).isoformat()
    spans = _parse_document_spans(text, default_title=default_title)
    sections = _build_sections(
        text,
        spans,
        default_title=default_title,
        max_words=cfg.max_words,
        target_words=cfg.target_words,
    )

    if not sections:
        raise ChunkingError(f"No readable sections found for source ID {source_id}.")

    chunks: list[TextChunk] = []
    buf_units: list[_Span] = []
    buf_words = 0
    buf_title: str | None = None

    def flush_buffer() -> None:
        nonlocal buf_units, buf_words, buf_title
        if not buf_units:
            return
        raw_start = buf_units[0].start
        raw_end = buf_units[-1].end
        start_offset, end_offset = _trim_span(text, raw_start, raw_end)
        chunk_body = text[start_offset:end_offset]
        if chunk_body:
            words = count_words(chunk_body)
            is_code = any(u.is_code for u in buf_units)
            chunks.append(
                TextChunk(
                    source_id=source_id,
                    chunk_index=len(chunks),
                    chunk_text=chunk_body,
                    section_title=buf_title,
                    word_count=words,
                    character_count=len(chunk_body),
                    start_offset=start_offset,
                    end_offset=end_offset,
                    is_code=is_code,
                    created_at=timestamp,
                )
            )
        buf_units = []
        buf_words = 0
        buf_title = None

    for sec in sections:
        sec_words = sec.word_count
        if buf_units and (buf_words >= cfg.min_words or buf_words + sec_words > cfg.max_words):
            flush_buffer()

        if buf_title is None:
            buf_title = sec.title

        for unit in sec.units:
            u_words = unit.word_count
            if not buf_units:
                buf_units = [unit]
                buf_words = u_words
                if buf_title is None:
                    buf_title = unit.section_title or sec.title
                continue

            heading_only_buf = all(u.kind == "heading" for u in buf_units)
            fits_target = buf_words + u_words <= cfg.target_words
            keep_code_or_min = (
                (unit.is_code or buf_words < cfg.min_words or heading_only_buf)
                and buf_words + u_words <= cfg.max_words
            )
            if fits_target or keep_code_or_min:
                buf_units.append(unit)
                buf_words += u_words
            else:
                prev_units = list(buf_units)
                flush_buffer()
                overlap_span = _compute_overlap_span(text, prev_units, unit, cfg)
                if overlap_span is not None:
                    buf_units = [overlap_span, unit]
                    buf_words = overlap_span.word_count + u_words
                else:
                    buf_units = [unit]
                    buf_words = u_words
                buf_title = sec.title or unit.section_title

    flush_buffer()

    if not chunks:
        raise ChunkingError(f"Chunking produced zero chunks for source ID {source_id}.")

    return chunks


def _load_extracted_metadata(extracted_dir: Path, source_id: int) -> dict[str, Any] | None:
    """Load extracted sidecar metadata JSON if present."""
    meta_path = extracted_dir / f"source_{source_id}.meta.json"
    if not meta_path.exists():
        return None
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not parse extracted metadata for source ID %s: %s", source_id, exc)
        return None


def save_chunks_json(
    source_record: dict[str, Any],
    chunks: list[TextChunk],
    config: ChunkConfig,
    *,
    extracted_file_path: Path,
    extracted_meta: dict[str, Any] | None = None,
    chunks_dir: Path | None = None,
    created_at: str | None = None,
) -> Path:
    """Atomically write source_<id>.chunks.json into agent/storage/chunks/."""
    source_id = int(source_record["id"])
    target_dir = chunks_dir or CHUNKS_STORAGE_DIR
    out_path = target_dir / f"source_{source_id}.chunks.json"
    timestamp = created_at or (chunks[0].created_at if chunks else datetime.now(timezone.utc).isoformat())

    title = str(
        (extracted_meta or {}).get("extracted_title")
        or (extracted_meta or {}).get("title")
        or source_record.get("title")
        or f"Source {source_id}"
    )

    payload = {
        "source": {
            "source_id": source_id,
            "title": str(source_record.get("title") or title),
            "extracted_title": title,
            "original_url_or_path": str(
                (extracted_meta or {}).get("original_url_or_path")
                or source_record.get("url_or_path")
                or ""
            ),
            "source_type": str(
                (extracted_meta or {}).get("source_type")
                or source_record.get("source_type")
                or ""
            ),
            "language": source_record.get("language"),
            "extracted_file_path": str(extracted_file_path),
        },
        "config": config.to_dict(),
        "chunk_count": len(chunks),
        "total_words": sum(c.word_count for c in chunks),
        "created_at": timestamp,
        "chunks": [c.to_dict() for c in chunks],
    }

    _atomic_write_text(out_path, json.dumps(payload, indent=2, ensure_ascii=False))
    return out_path


def is_already_chunked(source_id: int, *, chunks_dir: Path | None = None) -> bool:
    """Return True if a valid non-empty source_<id>.chunks.json file already exists."""
    target_dir = chunks_dir or CHUNKS_STORAGE_DIR
    chunks_path = target_dir / f"source_{source_id}.chunks.json"
    if not chunks_path.exists() or chunks_path.stat().st_size == 0:
        return False
    try:
        data = json.loads(chunks_path.read_text(encoding="utf-8"))
        return int(data.get("chunk_count", 0)) > 0 and isinstance(data.get("chunks"), list)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False


def chunk_source(
    source_record: dict[str, Any],
    *,
    conn: psycopg.Connection | None = None,
    extracted_dir: Path | None = None,
    chunks_dir: Path | None = None,
    config: ChunkConfig | None = None,
    created_at: str | None = None,
) -> ChunkSourceResult:
    """Read extracted text for one source, chunk it, and atomically save JSON output."""
    source_id = int(source_record["id"])
    title = str(source_record.get("title") or f"Source {source_id}")
    effective_extracted_dir = extracted_dir or EXTRACTED_STORAGE_DIR
    effective_chunks_dir = chunks_dir or CHUNKS_STORAGE_DIR
    cfg = config or ChunkConfig()

    logger.info("Chunking source ID: %s (%s)", source_id, title)

    try:
        txt_path = effective_extracted_dir / f"source_{source_id}.txt"
        if not txt_path.exists():
            raise ChunkingError(f"Extracted text file not found: {txt_path}")

        extracted_meta = _load_extracted_metadata(effective_extracted_dir, source_id)
        extracted_text = txt_path.read_text(encoding="utf-8")
        if not extracted_text.strip():
            raise ChunkingError(f"Extracted text file '{txt_path.name}' is empty.")

        default_title = (
            (extracted_meta or {}).get("extracted_title")
            or (extracted_meta or {}).get("title")
            or title
        )
        chunks = chunk_text_content(
            extracted_text,
            source_id=source_id,
            default_title=str(default_title) if default_title else None,
            config=cfg,
            created_at=created_at,
        )
        out_path = save_chunks_json(
            source_record=source_record,
            chunks=chunks,
            config=cfg,
            extracted_file_path=txt_path,
            extracted_meta=extracted_meta,
            chunks_dir=effective_chunks_dir,
            created_at=created_at,
        )

        if conn is not None:
            # Keep status='processing' until Milestone 6+ completes DB storage and summarization.
            update_source_status(conn, source_id, status="processing", error_message=None)

        total_words = sum(c.word_count for c in chunks)
        logger.info(
            "Chunks saved: %s (chunks=%d, total_words=%d)",
            out_path,
            len(chunks),
            total_words,
        )
        return ChunkSourceResult(
            source_id=source_id,
            title=title,
            chunk_count=len(chunks),
            total_words=total_words,
            chunks_file_path=str(out_path),
            chunk_status="success",
            db_status="processing",
        )
    except (ChunkingError, ValueError, OSError) as exc:
        err_msg = str(exc)
        logger.error("Failed to chunk source ID: %s (%s)", source_id, title)
        logger.error("%s", err_msg)
        if conn is not None:
            try:
                update_source_status(conn, source_id, status="failed", error_message=err_msg)
            except Exception as db_exc:
                logger.error("Failed to record chunking error for source ID %s: %s", source_id, db_exc)
        return ChunkSourceResult(
            source_id=source_id,
            title=title,
            chunk_count=0,
            total_words=0,
            chunks_file_path=None,
            chunk_status="failed",
            db_status="failed",
            error_message=err_msg,
        )
    except Exception as exc:
        err_msg = f"Unexpected chunking error: {exc}"
        logger.exception("Unexpected error chunking source ID: %s (%s)", source_id, title)
        if conn is not None:
            try:
                update_source_status(conn, source_id, status="failed", error_message=err_msg)
            except Exception as db_exc:
                logger.error("Failed to record chunking error for source ID %s: %s", source_id, db_exc)
        return ChunkSourceResult(
            source_id=source_id,
            title=title,
            chunk_count=0,
            total_words=0,
            chunks_file_path=None,
            chunk_status="failed",
            db_status="failed",
            error_message=err_msg,
        )
