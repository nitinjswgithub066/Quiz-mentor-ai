"""Milestone 3 Content Extractor: parse raw HTML/PDF/TXT/MD into clean, validated text."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg
from bs4 import BeautifulSoup, Tag
from psycopg.rows import dict_row
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from agent.source_fetcher import (
    RAW_STORAGE_DIR,
    _atomic_write_text,
    update_source_status,
)

logger = logging.getLogger(__name__)

AGENT_DIR = Path(__file__).resolve().parent
EXTRACTED_STORAGE_DIR = AGENT_DIR / "storage" / "extracted"
DEFAULT_MAX_INPUT_BYTES = 50 * 1024 * 1024  # 50 MiB
DEFAULT_MAX_EXTRACTED_CHARS = 2_000_000
DEFAULT_MIN_EXTRACTED_CHARS = 40

EXTENSION_FORMAT_MAP = {
    ".html": "html",
    ".htm": "html",
    ".xhtml": "html",
    ".pdf": "pdf",
    ".txt": "txt",
    ".md": "md",
    ".markdown": "md",
}

CONTENT_TYPE_FORMAT_MAP = {
    "text/html": "html",
    "application/xhtml+xml": "html",
    "application/pdf": "pdf",
    "text/plain": "txt",
    "text/markdown": "md",
}

BOILERPLATE_TAGS = {
    "script",
    "style",
    "noscript",
    "svg",
    "canvas",
    "iframe",
    "template",
    "nav",
    "footer",
    "aside",
    "form",
    "button",
    "input",
    "select",
    "textarea",
}

BOILERPLATE_ROLES = {"navigation", "banner", "contentinfo", "complementary", "search"}
BOILERPLATE_CLASS_HINTS = {
    "sphinxsidebar",
    "sphinxsidebarwrapper",
    "sidebar",
    "navbar",
    "nav-menu",
    "breadcrumbs",
    "breadcrumb",
    "cookie-banner",
    "related",
    "ad",
    "ads",
    "advertisement",
    "advert",
    "banner-ad",
    "sponsored",
    "promo",
}
BOILERPLATE_IDS = {"ad", "ads", "advertisement", "sidebar", "footer", "nav"}


class ExtractionError(Exception):
    """Raised when locating, parsing, or validating source content fails."""


@dataclass(frozen=True)
class ExtractionResult:
    """Structured outcome from extracting a single source."""

    source_id: int
    original_title: str
    original_url_or_path: str
    source_type: str
    detected_format: str | None
    raw_file_path: str | None
    extracted_title: str | None
    extracted_file_path: str | None
    meta_path: str | None
    extracted_at: str
    character_count: int
    extraction_status: str
    db_status: str
    error_message: str | None = None

    def to_metadata(self) -> dict[str, Any]:
        """Serialize extraction metadata using consistent agent metadata keys."""
        return {
            "source_id": self.source_id,
            "title": self.original_title,
            "original_title": self.original_title,
            "original_url_or_path": self.original_url_or_path,
            "source_type": self.source_type,
            "detected_format": self.detected_format,
            "raw_file_path": self.raw_file_path,
            "extracted_title": self.extracted_title,
            "extracted_file_path": self.extracted_file_path,
            "extracted_at": self.extracted_at,
            "character_count": self.character_count,
            "extraction_status": self.extraction_status,
            "error_message": self.error_message,
        }


def _is_within_roots(candidate: Path, roots: list[Path]) -> bool:
    """Return True if candidate resolves under any permitted root directory."""
    resolved = candidate.resolve()
    for root in roots:
        try:
            resolved.relative_to(root.resolve())
            return True
        except ValueError:
            continue
    return False


def _load_raw_metadata(raw_dir: Path, source_id: int) -> dict[str, Any] | None:
    """Load sidecar raw metadata JSON if present."""
    meta_path = raw_dir / f"source_{source_id}.meta.json"
    if not meta_path.exists():
        return None
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not parse raw metadata for source ID %s: %s", source_id, exc)
        return None


def locate_source_file(
    source_record: dict[str, Any],
    *,
    raw_dir: Path | None = None,
    allowed_local_roots: list[Path] | None = None,
) -> tuple[Path, dict[str, Any] | None]:
    """Locate the raw downloaded file or a permitted local source file."""
    source_id = int(source_record["id"])
    effective_raw_dir = raw_dir or RAW_STORAGE_DIR
    roots = allowed_local_roots or [effective_raw_dir, AGENT_DIR / "data"]
    raw_meta = _load_raw_metadata(effective_raw_dir, source_id)

    explicit_raw = source_record.get("raw_file_path")
    if explicit_raw:
        candidate = Path(str(explicit_raw))
        if not candidate.exists():
            raise ExtractionError(f"Raw file not found: {candidate}")
        if not _is_within_roots(candidate, roots):
            raise ExtractionError(f"Access denied outside permitted directories: {candidate}")
        return candidate, raw_meta

    if raw_meta and raw_meta.get("file_path"):
        meta_file = Path(str(raw_meta["file_path"]))
        if meta_file.exists() and _is_within_roots(meta_file, roots):
            return meta_file, raw_meta

    for ext in (".html", ".htm", ".pdf", ".txt", ".md", ".markdown"):
        candidate = effective_raw_dir / f"source_{source_id}{ext}"
        if candidate.exists():
            return candidate, raw_meta

    url_or_path = str(source_record.get("url_or_path") or "").strip()
    source_type = str(source_record.get("source_type") or "").strip().lower()
    if (
        source_type != "link"
        and url_or_path
        and not url_or_path.lower().startswith(("http://", "https://"))
    ):
        local_candidate = Path(url_or_path)
        if not local_candidate.is_absolute():
            local_candidate = (AGENT_DIR / local_candidate).resolve()
        if not _is_within_roots(local_candidate, roots):
            raise ExtractionError(
                f"Local path '{url_or_path}' is outside permitted directories."
            )
        if not local_candidate.exists():
            raise ExtractionError(f"Source file not found: {local_candidate}")
        return local_candidate, raw_meta

    raise ExtractionError(f"Raw file not found for source ID {source_id}.")


def detect_source_format(
    file_path: Path,
    source_record: dict[str, Any],
    raw_meta: dict[str, Any] | None = None,
) -> str:
    """Detect source format ('html', 'pdf', 'txt', 'md') from file metadata."""
    ext = file_path.suffix.lower()
    if ext in EXTENSION_FORMAT_MAP:
        return EXTENSION_FORMAT_MAP[ext]

    if raw_meta:
        content_type = str(raw_meta.get("content_type") or "").split(";", 1)[0].strip().lower()
        if content_type in CONTENT_TYPE_FORMAT_MAP:
            return CONTENT_TYPE_FORMAT_MAP[content_type]

    source_type = str(source_record.get("source_type") or "").strip().lower()
    if source_type == "pdf":
        return "pdf"

    raise ExtractionError(
        f"Unsupported source format '{ext or 'unknown'}' for file '{file_path.name}'."
    )


def _check_file_size(file_path: Path, max_bytes: int) -> None:
    """Ensure input file exists and does not exceed max_bytes."""
    size = file_path.stat().st_size
    if size == 0:
        raise ExtractionError(f"Source file '{file_path.name}' is empty.")
    if size > max_bytes:
        raise ExtractionError(
            f"Source file '{file_path.name}' ({size} bytes) exceeds limit ({max_bytes} bytes)."
        )


def _is_binary_bytes(raw_bytes: bytes) -> bool:
    """Detect NUL bytes or high ratio of non-text control characters."""
    if b"\x00" in raw_bytes:
        return True
    sample = raw_bytes[:8192]
    if not sample:
        return False
    control_count = sum(1 for b in sample if b < 32 and b not in (9, 10, 13))
    return (control_count / len(sample)) > 0.10


def _read_text_with_encoding(file_path: Path, max_bytes: int) -> str:
    """Read a text/HTML/Markdown file safely while detecting binary or encoding errors."""
    _check_file_size(file_path, max_bytes)
    raw_bytes = file_path.read_bytes()
    if _is_binary_bytes(raw_bytes):
        raise ExtractionError(f"Binary or corrupted content detected in '{file_path.name}'.")

    for encoding in ("utf-8-sig", "utf-8"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue

    raise ExtractionError(f"Encoding error: '{file_path.name}' is not valid UTF-8 text.")


def _normalize_prose_whitespace(text: str) -> str:
    """Collapse inline whitespace while keeping line structure clean."""
    return re.sub(r"[ \t]+", " ", text).strip()


def _should_strip_tag(tag: Tag) -> bool:
    """Return True if an HTML tag is boilerplate/navigation/ad that should be removed."""
    if getattr(tag, "attrs", None) is None:
        return False
    name = (tag.name or "").lower()
    if name in BOILERPLATE_TAGS:
        return True
    role = str(tag.get("role") or "").strip().lower()
    if role in BOILERPLATE_ROLES:
        return True
    tag_id = str(tag.get("id") or "").strip().lower()
    if tag_id in BOILERPLATE_IDS:
        return True
    raw_classes = tag.get("class")
    if isinstance(raw_classes, list):
        classes = {c.strip().lower() for c in raw_classes if isinstance(c, str)}
        if classes & BOILERPLATE_CLASS_HINTS:
            return True
    return False


def _format_html_blocks(root: Tag) -> list[str]:
    """Extract ordered readable text blocks from a cleaned HTML container."""
    blocks: list[str] = []
    heading_levels = {"h1": "#", "h2": "##", "h3": "###", "h4": "####", "h5": "#####", "h6": "######"}

    def walk(node: Tag) -> None:
        for child in node.children:
            if not isinstance(child, Tag):
                continue
            tag_name = (child.name or "").lower()

            if tag_name in heading_levels:
                heading_text = _normalize_prose_whitespace(child.get_text(" ", strip=True))
                if heading_text:
                    blocks.append(f"{heading_levels[tag_name]} {heading_text}")
            elif tag_name == "pre":
                code_text = child.get_text("\n", strip=False).strip("\n")
                if code_text.strip():
                    blocks.append(f"```\n{code_text}\n```")
            elif tag_name in {"p", "blockquote", "dt", "dd"}:
                para_text = _normalize_prose_whitespace(child.get_text(" ", strip=True))
                if para_text:
                    blocks.append(para_text)
            elif tag_name == "li":
                # Keep direct item text separate from nested lists walked recursively
                nested_lists = child.find_all(["ul", "ol"], recursive=False)
                if nested_lists:
                    parts: list[str] = []
                    for sub in child.children:
                        if isinstance(sub, Tag) and (sub.name or "").lower() in {"ul", "ol"}:
                            continue
                        parts.append(sub.get_text(" ", strip=True) if isinstance(sub, Tag) else str(sub))
                    item_text = _normalize_prose_whitespace(" ".join(parts))
                    if item_text:
                        blocks.append(f"- {item_text}")
                    for sub_list in nested_lists:
                        walk(sub_list)
                else:
                    item_text = _normalize_prose_whitespace(child.get_text(" ", strip=True))
                    if item_text:
                        blocks.append(f"- {item_text}")
            elif tag_name == "tr":
                cells = [
                    _normalize_prose_whitespace(cell.get_text(" ", strip=True))
                    for cell in child.find_all(["th", "td"], recursive=False)
                ]
                cells = [c for c in cells if c]
                if cells:
                    blocks.append(" | ".join(cells))
            else:
                walk(child)

    walk(root)

    if not blocks:
        fallback_lines = [
            _normalize_prose_whitespace(line)
            for line in root.get_text("\n").splitlines()
        ]
        blocks = [line for line in fallback_lines if line]

    deduped_blocks: list[str] = []
    for block in blocks:
        if not deduped_blocks or deduped_blocks[-1] != block:
            deduped_blocks.append(block)
    return deduped_blocks


def extract_html_content(raw_html: str) -> tuple[str | None, str]:
    """Parse raw HTML, remove navigation/scripts, and extract clean readable text."""
    if not raw_html or not raw_html.strip():
        raise ExtractionError("Invalid HTML: empty input.")
    if "\x00" in raw_html:
        raise ExtractionError("Invalid HTML: binary NUL byte encountered.")

    soup = BeautifulSoup(raw_html, "html.parser")
    if soup.find() is None:
        raise ExtractionError("Invalid HTML: no HTML markup elements found.")

    extracted_title: str | None = None
    if soup.title:
        title_candidate = _normalize_prose_whitespace(soup.title.get_text(" ", strip=True))
        if title_candidate:
            extracted_title = title_candidate

    content_root = (
        soup.find("main")
        or soup.find("article")
        # pyrefly: ignore[no-matching-overload]
        or soup.find(attrs={"role": "main"})
        or soup.body
        or soup
    )

    for tag in list(content_root.find_all(True)):
        if getattr(tag, "attrs", None) is None:
            continue
        if _should_strip_tag(tag):
            tag.decompose()
            continue
        if (tag.name or "").lower() == "header" and tag.find("h1") is None:
            tag.decompose()

    if not extracted_title:
        first_h1 = content_root.find("h1")
        if first_h1:
            h1_text = _normalize_prose_whitespace(first_h1.get_text(" ", strip=True))
            if h1_text:
                extracted_title = h1_text

    blocks = _format_html_blocks(content_root)
    cleaned_text = "\n\n".join(blocks).strip()
    return extracted_title, cleaned_text


def extract_pdf_content(
    file_path: Path,
    *,
    max_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> tuple[str | None, str]:
    """Read a PDF page by page in order and extract readable text without OCR."""
    _check_file_size(file_path, max_bytes)
    try:
        reader = PdfReader(str(file_path))
        if reader.is_encrypted:
            try:
                decrypt_result = reader.decrypt("")
            except Exception as exc:
                raise ExtractionError(f"Encrypted PDF cannot be read: {exc}") from exc
            if decrypt_result == 0:
                raise ExtractionError("PDF is password-protected and cannot be extracted.")

        extracted_title: str | None = None
        if reader.metadata and getattr(reader.metadata, "title", None):
            # pyrefly: ignore[unnecessary-type-conversion]
            meta_title = _normalize_prose_whitespace(str(reader.metadata.title))
            if meta_title:
                extracted_title = meta_title

        page_sections: list[str] = []
        for page in reader.pages:
            raw_page_text = page.extract_text() or ""
            normalized_lines = [
                _normalize_prose_whitespace(line)
                for line in raw_page_text.replace("\r\n", "\n").splitlines()
            ]
            cleaned_page = "\n".join(line for line in normalized_lines if line)
            if cleaned_page:
                page_sections.append(cleaned_page)
    except ExtractionError:
        raise
    except (PdfReadError, Exception) as exc:
        raise ExtractionError(f"Corrupted or unreadable PDF '{file_path.name}': {exc}") from exc

    if not page_sections:
        raise ExtractionError(
            f"PDF '{file_path.name}' contains no extractable text (possibly image-only or empty)."
        )

    return extracted_title, "\n\n".join(page_sections).strip()


def extract_plain_text_content(
    file_path: Path,
    *,
    is_markdown: bool,
    max_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> tuple[str | None, str]:
    """Extract and normalize TXT or Markdown while preserving headings and code blocks."""
    raw_text = _read_text_with_encoding(file_path, max_bytes=max_bytes)
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")

    lines = [line.rstrip() for line in normalized.splitlines()]
    collapsed = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()

    extracted_title: str | None = None
    if is_markdown:
        for line in collapsed.splitlines():
            match = re.match(r"^#\s+(.+)$", line.strip())
            if match:
                extracted_title = match.group(1).strip()
                break
    elif collapsed:
        first_line = collapsed.splitlines()[0].strip()
        if 0 < len(first_line) <= 120:
            extracted_title = first_line

    return extracted_title, collapsed


def validate_extracted_content(
    text: str,
    *,
    min_chars: int = DEFAULT_MIN_EXTRACTED_CHARS,
    max_chars: int = DEFAULT_MAX_EXTRACTED_CHARS,
) -> str:
    """Validate extracted text is non-empty, readable, non-binary, and safely bounded."""
    if not text or not text.strip():
        raise ExtractionError("Extracted content is empty.")

    cleaned = text.strip()
    if "\x00" in cleaned:
        raise ExtractionError("Extracted content contains binary NUL bytes.")

    control_chars = sum(1 for ch in cleaned[:8192] if ord(ch) < 32 and ch not in "\n\r\t")
    if control_chars / min(len(cleaned), 8192) > 0.05:
        raise ExtractionError("Extracted content appears binary or corrupted.")

    if len(cleaned) < min_chars:
        raise ExtractionError(
            f"Extracted content too short ({len(cleaned)} chars; minimum {min_chars}) — "
            "likely boilerplate or empty page."
        )

    alpha_words = re.findall(r"[A-Za-z]{2,}", cleaned)
    if len(alpha_words) < 5:
        raise ExtractionError(
            "Extracted content lacks meaningful readable words."
        )

    if len(cleaned) > max_chars:
        logger.warning(
            "Extracted text (%d chars) exceeds limit (%d chars); truncating safely.",
            len(cleaned),
            max_chars,
        )
        truncated = cleaned[:max_chars]
        last_break = truncated.rfind("\n")
        if last_break > max_chars // 2:
            truncated = truncated[:last_break]
        cleaned = truncated.rstrip()

    return cleaned


def save_extracted_content(
    source_id: int,
    text: str,
    metadata: dict[str, Any],
    *,
    extracted_dir: Path | None = None,
) -> tuple[Path, Path]:
    """Atomically write source_<id>.txt and source_<id>.meta.json into storage/extracted/."""
    target_dir = extracted_dir or EXTRACTED_STORAGE_DIR
    txt_path = target_dir / f"source_{source_id}.txt"
    meta_path = target_dir / f"source_{source_id}.meta.json"

    final_meta = {
        **metadata,
        "extracted_file_path": str(txt_path),
    }

    _atomic_write_text(txt_path, text)
    _atomic_write_text(meta_path, json.dumps(final_meta, indent=2, ensure_ascii=False))
    return txt_path, meta_path


def is_already_extracted(source_id: int, *, extracted_dir: Path | None = None) -> bool:
    """Return True if a source already has a valid extracted .txt and success metadata."""
    target_dir = extracted_dir or EXTRACTED_STORAGE_DIR
    txt_path = target_dir / f"source_{source_id}.txt"
    meta_path = target_dir / f"source_{source_id}.meta.json"
    if not txt_path.exists() or not meta_path.exists():
        return False
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        return meta.get("extraction_status") == "success" and txt_path.stat().st_size > 0
    except (OSError, json.JSONDecodeError):
        return False


def fetch_extractable_sources(conn: psycopg.Connection, limit: int = 10) -> list[dict[str, Any]]:
    """Query sources currently in 'processing' status ordered by id."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT id, title, url_or_path, source_type, language, status, added_at, content_hash
            FROM sources
            WHERE status = 'processing'
            ORDER BY id ASC
            LIMIT %s;
            """,
            (limit,),
        )
        return list(cur.fetchall())


def extract_source(
    source_record: dict[str, Any],
    *,
    conn: psycopg.Connection | None = None,
    raw_dir: Path | None = None,
    extracted_dir: Path | None = None,
    allowed_local_roots: list[Path] | None = None,
    min_chars: int = DEFAULT_MIN_EXTRACTED_CHARS,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
    max_extracted_chars: int = DEFAULT_MAX_EXTRACTED_CHARS,
) -> ExtractionResult:
    """Extract, validate, and atomically save clean text for one source record."""
    source_id = int(source_record["id"])
    original_title = str(source_record.get("title") or f"Source {source_id}")
    original_url_or_path = str(source_record.get("url_or_path") or "")
    source_type = str(source_record.get("source_type") or "")
    extracted_at = datetime.now(timezone.utc).isoformat()

    detected_format: str | None = None
    raw_file_path_str: str | None = None

    logger.info("Extracting source ID: %s (%s)", source_id, original_title)

    try:
        raw_file_path, raw_meta = locate_source_file(
            source_record,
            raw_dir=raw_dir,
            allowed_local_roots=allowed_local_roots,
        )
        raw_file_path_str = str(raw_file_path)
        detected_format = detect_source_format(raw_file_path, source_record, raw_meta)

        if detected_format == "html":
            raw_html = _read_text_with_encoding(raw_file_path, max_bytes=max_input_bytes)
            extracted_title, raw_extracted = extract_html_content(raw_html)
        elif detected_format == "pdf":
            extracted_title, raw_extracted = extract_pdf_content(
                raw_file_path,
                max_bytes=max_input_bytes,
            )
        elif detected_format in {"txt", "md"}:
            extracted_title, raw_extracted = extract_plain_text_content(
                raw_file_path,
                is_markdown=(detected_format == "md"),
                max_bytes=max_input_bytes,
            )
        else:
            raise ExtractionError(f"Unsupported format: {detected_format}")

        validated_text = validate_extracted_content(
            raw_extracted,
            min_chars=min_chars,
            max_chars=max_extracted_chars,
        )

        effective_extracted_dir = extracted_dir or EXTRACTED_STORAGE_DIR
        txt_target = effective_extracted_dir / f"source_{source_id}.txt"
        result = ExtractionResult(
            source_id=source_id,
            original_title=original_title,
            original_url_or_path=original_url_or_path,
            source_type=source_type,
            detected_format=detected_format,
            raw_file_path=raw_file_path_str,
            extracted_title=extracted_title or original_title,
            extracted_file_path=str(txt_target),
            meta_path=None,
            extracted_at=extracted_at,
            character_count=len(validated_text),
            extraction_status="success",
            db_status="processing",
            error_message=None,
        )

        txt_path, meta_path = save_extracted_content(
            source_id=source_id,
            text=validated_text,
            metadata=result.to_metadata(),
            extracted_dir=effective_extracted_dir,
        )

        if conn is not None:
            # Keep status='processing' until Milestones 4-6 complete the pipeline.
            update_source_status(conn, source_id, status="processing", error_message=None)

        logger.info(
            "Extracted text saved: %s (format=%s, chars=%d)",
            txt_path,
            detected_format,
            len(validated_text),
        )
        return ExtractionResult(
            source_id=source_id,
            original_title=original_title,
            original_url_or_path=original_url_or_path,
            source_type=source_type,
            detected_format=detected_format,
            raw_file_path=raw_file_path_str,
            extracted_title=result.extracted_title,
            extracted_file_path=str(txt_path),
            meta_path=str(meta_path),
            extracted_at=extracted_at,
            character_count=len(validated_text),
            extraction_status="success",
            db_status="processing",
            error_message=None,
        )
    except (ExtractionError, ValueError, OSError) as exc:
        err_msg = str(exc)
        logger.error("Failed to extract source ID: %s (%s)", source_id, original_title)
        logger.error("%s", err_msg)
        if conn is not None:
            try:
                update_source_status(conn, source_id, status="failed", error_message=err_msg)
            except Exception as db_exc:
                logger.error("Failed to record extraction error for source ID %s: %s", source_id, db_exc)
        return ExtractionResult(
            source_id=source_id,
            original_title=original_title,
            original_url_or_path=original_url_or_path,
            source_type=source_type,
            detected_format=detected_format,
            raw_file_path=raw_file_path_str,
            extracted_title=None,
            extracted_file_path=None,
            meta_path=None,
            extracted_at=extracted_at,
            character_count=0,
            extraction_status="failed",
            db_status="failed",
            error_message=err_msg,
        )
    except Exception as exc:
        err_msg = f"Unexpected extraction error: {exc}"
        logger.exception("Unexpected error extracting source ID: %s (%s)", source_id, original_title)
        if conn is not None:
            try:
                update_source_status(conn, source_id, status="failed", error_message=err_msg)
            except Exception as db_exc:
                logger.error("Failed to record extraction error for source ID %s: %s", source_id, db_exc)
        return ExtractionResult(
            source_id=source_id,
            original_title=original_title,
            original_url_or_path=original_url_or_path,
            source_type=source_type,
            detected_format=detected_format,
            raw_file_path=raw_file_path_str,
            extracted_title=None,
            extracted_file_path=None,
            meta_path=None,
            extracted_at=extracted_at,
            character_count=0,
            extraction_status="failed",
            db_status="failed",
            error_message=err_msg,
        )
