"""Milestone 2 Source Fetcher: URL validation, safe HTTP retrieval, and raw HTML storage."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import socket
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

import psycopg
import requests
from bs4 import BeautifulSoup
from psycopg.rows import dict_row

logger = logging.getLogger(__name__)

RAW_STORAGE_DIR = Path(__file__).resolve().parent / "storage" / "raw"
DEFAULT_TIMEOUT_SECONDS = 15.0
DEFAULT_MAX_BYTES = 10 * 1024 * 1024  # 10 MiB
DEFAULT_MAX_RETRIES = 2
DEFAULT_MAX_REDIRECTS = 5
DEFAULT_BACKOFF_SECONDS = 1.0
USER_AGENT = "QuizMentorAI-SourceFetcher/1.0 (+educational-source-ingestion)"
ALLOWED_CONTENT_TYPES = {"text/html", "application/xhtml+xml"}
ALLOWED_SCHEMES = {"http", "https"}
VALID_STATUSES = {"pending", "processing", "processed", "failed"}
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}
BLOCKED_HOSTNAMES = {"localhost", "localhost.localdomain"}
BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal")

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPResolver = Callable[[str, int], list[IPAddress]]


class SourceFetchError(Exception):
    """Raised when URL validation, HTTP fetching, or HTML validation fails."""


@dataclass(frozen=True)
class FetchResult:
    """Raw HTTP fetch outcome before persistence."""

    original_url: str
    final_url: str
    http_status: int
    content_type: str
    content: str
    fetched_at: str


@dataclass(frozen=True)
class ProcessResult:
    """Outcome of processing a single source record."""

    source_id: int
    title: str
    status: str
    file_path: str | None = None
    meta_path: str | None = None
    content_hash: str | None = None
    http_status: int | None = None
    error_message: str | None = None


def _is_public_ip(ip_obj: IPAddress) -> bool:
    """Return True only when an IP address is globally routable and non-internal."""
    return (
        ip_obj.is_global
        and not ip_obj.is_private
        and not ip_obj.is_loopback
        and not ip_obj.is_link_local
        and not ip_obj.is_multicast
        and not ip_obj.is_reserved
        and not ip_obj.is_unspecified
    )


def _default_resolve_host_ips(hostname: str, port: int) -> list[IPAddress]:
    """Resolve a hostname (or IP literal) into IP address objects."""
    try:
        return [ipaddress.ip_address(hostname)]
    except ValueError:
        pass

    try:
        addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SourceFetchError(f"DNS resolution failed for host '{hostname}': {exc}") from exc

    ips: list[IPAddress] = []
    for entry in addr_info:
        sockaddr = entry[4]
        if not sockaddr:
            continue
        # pyrefly: ignore[missing-attribute]
        raw_ip = sockaddr[0].split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        if ip_obj not in ips:
            ips.append(ip_obj)

    if not ips:
        raise SourceFetchError(f"No IP addresses resolved for host '{hostname}'.")
    return ips


def validate_source_url(
    url: str,
    *,
    resolve_ips: IPResolver | None = None,
) -> str:
    """Validate that a source URL is a public HTTP/HTTPS URL safe from SSRF."""
    if not isinstance(url, str) or not url.strip():
        raise SourceFetchError("Invalid URL: empty value.")

    cleaned = url.strip()
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise SourceFetchError(f"Unsupported URL scheme '{scheme or 'none'}'; only http/https allowed.")

    if parsed.username or parsed.password:
        raise SourceFetchError("Invalid URL: embedded credentials are not allowed.")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise SourceFetchError("Invalid URL: missing hostname.")

    if hostname in BLOCKED_HOSTNAMES or hostname.endswith(BLOCKED_HOST_SUFFIXES):
        raise SourceFetchError(f"Blocked internal/local hostname '{hostname}'.")

    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise SourceFetchError(f"Invalid URL port: {exc}") from exc

    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        resolved_ips = [ip_literal]
    else:
        resolver = resolve_ips or _default_resolve_host_ips
        resolved_ips = resolver(hostname, port)

    for ip_obj in resolved_ips:
        if not _is_public_ip(ip_obj):
            raise SourceFetchError(
                f"Blocked non-public destination IP '{ip_obj}' for host '{hostname}'."
            )

    return cleaned


def calculate_content_hash(content: str | bytes) -> str:
    """Calculate the SHA-256 hex digest of raw content."""
    payload = content.encode("utf-8") if isinstance(content, str) else content
    return hashlib.sha256(payload).hexdigest()


def _validate_html_payload(raw_html: str) -> None:
    """Perform lightweight HTML sanity checking without modifying raw content."""
    if not raw_html or not raw_html.strip():
        raise SourceFetchError("Downloaded HTML content is empty.")
    soup = BeautifulSoup(raw_html, "html.parser")
    if soup is None:
        raise SourceFetchError("Unable to parse HTML response.")


def _read_bounded_body(resp: requests.Response, max_bytes: int) -> bytes:
    """Read streamed response bytes while enforcing max_bytes."""
    content_length = resp.headers.get("Content-Length")
    if content_length:
        try:
            declared = int(content_length)
        except ValueError:
            declared = None
        if declared is not None and declared > max_bytes:
            raise SourceFetchError(
                f"Response Content-Length ({declared} bytes) exceeds limit ({max_bytes} bytes)."
            )

    chunks: list[bytes] = []
    total_bytes = 0
    for chunk in resp.iter_content(chunk_size=65536):
        if not chunk:
            continue
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            raise SourceFetchError(
                f"Response size exceeded limit ({max_bytes} bytes) during download."
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _decode_html(raw_bytes: bytes, resp: requests.Response) -> str:
    """Decode downloaded HTML bytes to a UTF-8 Python string without re-reading resp.content."""
    content_type = (resp.headers.get("Content-Type") or "").lower()
    if "charset=" in content_type and resp.encoding:
        try:
            return raw_bytes.decode(resp.encoding)
        except (LookupError, UnicodeDecodeError):
            pass

    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        pass

    try:
        from charset_normalizer import from_bytes

        best = from_bytes(raw_bytes).best()
        if best is not None:
            return str(best)
    except Exception:
        pass

    return raw_bytes.decode("utf-8", errors="replace")


def _fetch_following_validated_redirects(
    session: requests.Session,
    initial_url: str,
    *,
    timeout: float,
    max_bytes: int,
    max_redirects: int,
    resolve_ips: IPResolver | None,
) -> FetchResult:
    """Fetch a URL while validating every redirect target before requesting it."""
    current_url = validate_source_url(initial_url, resolve_ips=resolve_ips)
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
    }

    for _ in range(max_redirects + 1):
        resp = session.get(
            current_url,
            headers=headers,
            timeout=timeout,
            stream=True,
            allow_redirects=False,
        )
        try:
            status = resp.status_code

            if status in REDIRECT_STATUS_CODES:
                location = resp.headers.get("Location")
                if not location:
                    raise SourceFetchError(f"HTTP {status} redirect missing Location header.")
                next_url = urljoin(current_url, location.strip())
                current_url = validate_source_url(next_url, resolve_ips=resolve_ips)
                continue

            if status in RETRYABLE_STATUS_CODES:
                reason = resp.reason or "Retryable HTTP error"
                raise _RetryableFetchError(f"HTTP {status} {reason}".strip())

            if 400 <= status < 500:
                reason = resp.reason or "Client error"
                raise SourceFetchError(f"HTTP {status} {reason}".strip())

            if not (200 <= status < 300):
                raise SourceFetchError(f"Unexpected HTTP status {status}")

            raw_ct = resp.headers.get("Content-Type", "")
            media_type = raw_ct.split(";", 1)[0].strip().lower()
            if media_type not in ALLOWED_CONTENT_TYPES:
                raise SourceFetchError(
                    f"Unsupported content type '{media_type or 'missing'}'; expected HTML."
                )

            raw_bytes = _read_bounded_body(resp, max_bytes=max_bytes)
            html_text = _decode_html(raw_bytes, resp)
            _validate_html_payload(html_text)
            fetched_at = datetime.now(timezone.utc).isoformat()
            return FetchResult(
                original_url=initial_url,
                final_url=current_url,
                http_status=status,
                content_type=media_type,
                content=html_text,
                fetched_at=fetched_at,
            )
        finally:
            resp.close()

    raise SourceFetchError(f"Exceeded maximum redirects ({max_redirects}).")


class _RetryableFetchError(SourceFetchError):
    """Internal marker for transient HTTP errors eligible for retry."""


def fetch_source(
    url: str,
    *,
    session: requests.Session | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_retries: int = DEFAULT_MAX_RETRIES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
    resolve_ips: IPResolver | None = None,
) -> FetchResult:
    """Validate URL and download raw HTML with retries on transient errors."""
    validated_url = validate_source_url(url, resolve_ips=resolve_ips)

    owns_session = session is None
    sess = session or requests.Session()
    try:
        last_error: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                return _fetch_following_validated_redirects(
                    sess,
                    validated_url,
                    timeout=timeout,
                    max_bytes=max_bytes,
                    max_redirects=max_redirects,
                    resolve_ips=resolve_ips,
                )
            except (_RetryableFetchError, requests.Timeout, requests.ConnectionError) as exc:
                last_error = exc
                if attempt < max_retries:
                    delay = backoff_seconds * (2**attempt)
                    logger.warning(
                        "Transient fetch error for %s (attempt %d/%d): %s; retrying in %.1fs",
                        validated_url,
                        attempt + 1,
                        max_retries + 1,
                        exc,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                if isinstance(exc, requests.Timeout):
                    raise SourceFetchError(f"Request timed out after {timeout}s.") from exc
                if isinstance(exc, requests.ConnectionError):
                    raise SourceFetchError(f"Connection error: {exc}") from exc
                raise SourceFetchError(str(exc)) from exc
            except requests.RequestException as exc:
                raise SourceFetchError(f"HTTP request failed: {exc}") from exc

        raise SourceFetchError(f"Failed after {max_retries + 1} attempts: {last_error}")
    finally:
        if owns_session:
            sess.close()


def _atomic_write_text(target_path: Path, text: str) -> None:
    """Write text atomically to target_path using a temp file in the same directory."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_path.parent,
            prefix=f".{target_path.stem}_",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(text)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def save_raw_content(
    source_id: int,
    content: str,
    metadata: dict[str, Any],
    storage_dir: Path | None = None,
) -> tuple[Path, Path]:
    """Atomically save raw HTML and sidecar JSON metadata into agent/storage/raw/."""
    target_dir = storage_dir or RAW_STORAGE_DIR
    html_path = target_dir / f"source_{source_id}.html"
    meta_path = target_dir / f"source_{source_id}.meta.json"

    enriched_meta = {
        **metadata,
        "source_id": source_id,
        "file_path": str(html_path),
    }

    _atomic_write_text(html_path, content)
    _atomic_write_text(meta_path, json.dumps(enriched_meta, indent=2, ensure_ascii=False))
    return html_path, meta_path


def fetch_pending_sources(conn: psycopg.Connection, limit: int = 10) -> list[dict[str, Any]]:
    """Query pending HTTP/link sources ordered by id without modifying rows."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT id, title, url_or_path, source_type, language, status, added_at
            FROM sources
            WHERE status = 'pending'
              AND source_type = 'link'
            ORDER BY id ASC
            LIMIT %s;
            """,
            (limit,),
        )
        return list(cur.fetchall())


def claim_pending_sources(conn: psycopg.Connection, limit: int = 10) -> list[dict[str, Any]]:
    """Atomically claim pending link sources for this worker using FOR UPDATE SKIP LOCKED."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            WITH claimed AS (
                SELECT id
                FROM sources
                WHERE status = 'pending'
                  AND source_type = 'link'
                ORDER BY id ASC
                LIMIT %s
                FOR UPDATE SKIP LOCKED
            )
            UPDATE sources s
            SET status = 'processing',
                error_message = NULL
            FROM claimed
            WHERE s.id = claimed.id
            RETURNING s.id, s.title, s.url_or_path, s.source_type, s.language, s.status, s.added_at;
            """,
            (limit,),
        )
        rows = list(cur.fetchall())
    conn.commit()
    return sorted(rows, key=lambda r: r["id"])


def update_source_status(
    conn: psycopg.Connection,
    source_id: int,
    status: str,
    error_message: str | None = None,
    content_hash: str | None = None,
) -> None:
    """Update a source's status, error_message, and optional content_hash."""
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid source status '{status}'")

    truncated_error = error_message[:1000] if error_message else None
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE sources
            SET status = %s,
                error_message = %s,
                content_hash = COALESCE(%s, content_hash)
            WHERE id = %s;
            """,
            (status, truncated_error, content_hash, source_id),
        )
    conn.commit()


def process_source(
    conn: psycopg.Connection,
    source: dict[str, Any],
    *,
    storage_dir: Path | None = None,
    session: requests.Session | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
    resolve_ips: IPResolver | None = None,
    mark_processing_if_pending: bool = True,
) -> ProcessResult:
    """Fetch, hash, and store raw HTML for one source, updating DB state safely."""
    source_id = int(source["id"])
    title = str(source["title"])
    url = str(source["url_or_path"])

    logger.info("Fetching source ID: %s (%s)", source_id, title)

    if mark_processing_if_pending and source.get("status") == "pending":
        update_source_status(conn, source_id, "processing", error_message=None)

    try:
        fetched = fetch_source(
            url,
            session=session,
            timeout=timeout,
            max_bytes=max_bytes,
            max_retries=max_retries,
            backoff_seconds=backoff_seconds,
            resolve_ips=resolve_ips,
        )
        content_hash = calculate_content_hash(fetched.content)
        metadata = {
            "source_id": source_id,
            "title": title,
            "language": source.get("language"),
            "original_url": fetched.original_url,
            "final_url": fetched.final_url,
            "fetched_at": fetched.fetched_at,
            "content_type": fetched.content_type,
            "http_status": fetched.http_status,
            "content_hash": content_hash,
            "content_bytes": len(fetched.content.encode("utf-8")),
        }
        html_path, meta_path = save_raw_content(
            source_id=source_id,
            content=fetched.content,
            metadata=metadata,
            storage_dir=storage_dir,
        )
        update_source_status(
            conn,
            source_id,
            status="processing",
            error_message=None,
            content_hash=content_hash,
        )
        logger.info(
            "Raw HTML saved: %s (HTTP %s, sha256=%s)",
            html_path,
            fetched.http_status,
            content_hash,
        )
        return ProcessResult(
            source_id=source_id,
            title=title,
            status="processing",
            file_path=str(html_path),
            meta_path=str(meta_path),
            content_hash=content_hash,
            http_status=fetched.http_status,
        )
    except (SourceFetchError, ValueError, OSError) as exc:
        err_msg = str(exc)
        logger.error("Failed to fetch source ID: %s (%s)", source_id, title)
        logger.error("%s", err_msg)
        try:
            update_source_status(conn, source_id, status="failed", error_message=err_msg)
        except Exception as db_exc:
            logger.error("Failed to record error status for source ID %s: %s", source_id, db_exc)
        return ProcessResult(
            source_id=source_id,
            title=title,
            status="failed",
            error_message=err_msg,
        )
    except Exception as exc:
        err_msg = f"Unexpected error: {exc}"
        logger.exception("Unexpected error fetching source ID: %s (%s)", source_id, title)
        try:
            update_source_status(conn, source_id, status="failed", error_message=err_msg)
        except Exception as db_exc:
            logger.error("Failed to record error status for source ID %s: %s", source_id, db_exc)
        return ProcessResult(
            source_id=source_id,
            title=title,
            status="failed",
            error_message=err_msg,
        )
