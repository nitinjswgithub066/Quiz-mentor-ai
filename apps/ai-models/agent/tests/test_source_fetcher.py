"""Tests for Milestone 2 Source Fetcher covering all 12 required scenarios."""

from __future__ import annotations

import ipaddress
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from agent import run_ingestion, source_fetcher, source_registry


def _public_dns(_hostname: str, _port: int):
    return [ipaddress.ip_address("93.184.216.34")]


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        body: bytes = b"<html><body><h1>Docs</h1></body></html>",
        headers: dict[str, str] | None = None,
        reason: str = "OK",
        encoding: str | None = "ISO-8859-1",
        chunks: list[bytes] | None = None,
    ) -> None:
        self.status_code = status_code
        self._body = body
        self.headers = headers if headers is not None else {"Content-Type": "text/html"}
        self.reason = reason
        self.encoding = encoding
        self._chunks = chunks
        self.closed = False

    @property
    def apparent_encoding(self):
        raise RuntimeError("The content for this response was already consumed")

    def iter_content(self, chunk_size: int = 65536):
        if self._chunks is not None:
            for ch in self._chunks:
                yield ch
            return
        for idx in range(0, len(self._body), chunk_size):
            yield self._body[idx : idx + chunk_size]

    def close(self) -> None:
        self.closed = True


class _FakeSession:
    def __init__(self, handler) -> None:
        self._handler = handler
        self.calls: list[str] = []

    def get(self, url: str, **kwargs):
        self.calls.append(url)
        return self._handler(url, **kwargs)

    def close(self) -> None:
        pass


class _InMemoryCursor:
    def __init__(self, db: "_InMemoryDB") -> None:
        self.db = db
        self._rows: list = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql: str, params=()):
        norm = " ".join(sql.split())
        if norm.startswith("CREATE TABLE") or norm.startswith("CREATE INDEX"):
            self._rows = []
            return
        if norm.startswith("SELECT id FROM sources WHERE url_or_path = %s"):
            # pyrefly: ignore[bad-index]
            url = params[0]
            matches = [(r["id"],) for r in self.db.rows if r["url_or_path"] == url]
            self._rows = matches[:1]
            return
        if norm.startswith("INSERT INTO sources"):
            if len(params) == 6:
                title, url, stype, lang, status, added_at = params
            else:
                # pyrefly: ignore[bad-unpacking]
                title, url, stype, lang, status = params
                added_at = "2026-12-04T00:00:00Z"
            self.db.next_id += 1
            self.db.rows.append(
                {
                    "id": self.db.next_id,
                    "title": title,
                    "url_or_path": url,
                    "source_type": stype,
                    "language": lang,
                    "status": status,
                    "added_at": added_at,
                    "processed_at": None,
                    "error_message": None,
                    "content_hash": None,
                }
            )
            self._rows = []
            return
        if "WITH claimed AS" in norm:
            # pyrefly: ignore[bad-index]
            limit = int(params[0])
            claimed = [
                r for r in sorted(self.db.rows, key=lambda x: x["id"])
                if r["status"] == "pending" and r["source_type"] == "link"
            ][:limit]
            for r in claimed:
                r["status"] = "processing"
                r["error_message"] = None
            self._rows = [dict(r) for r in claimed]
            return
        if norm.startswith("UPDATE sources SET status = %s"):
            # pyrefly: ignore[bad-unpacking]
            status, error_message, content_hash, source_id = params
            for r in self.db.rows:
                if r["id"] == source_id:
                    r["status"] = status
                    r["error_message"] = error_message
                    if content_hash is not None:
                        r["content_hash"] = content_hash
            self._rows = []
            return
        if "FROM sources WHERE status = 'pending'" in norm:
            # pyrefly: ignore[bad-index]
            limit = int(params[0])
            pending = [
                dict(r) for r in sorted(self.db.rows, key=lambda x: x["id"])
                if r["status"] == "pending" and r["source_type"] == "link"
            ][:limit]
            self._rows = pending
            return
        if "FROM sources ORDER BY id ASC" in norm:
            self._rows = [dict(r) for r in sorted(self.db.rows, key=lambda x: x["id"])]
            return
        raise NotImplementedError(f"Unhandled SQL in fake DB: {norm}")

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _InMemoryDB:
    def __init__(self, initial_rows: list[dict] | None = None) -> None:
        self.rows: list[dict] = [dict(r) for r in (initial_rows or [])]
        self.next_id = max((r["id"] for r in self.rows), default=0)
        self.commits = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def cursor(self, row_factory=None):
        return _InMemoryCursor(self)

    def commit(self) -> None:
        self.commits += 1


class SourceFetcherTests(unittest.TestCase):
    # 1. Valid accessible educational documentation URL
    def test_valid_url_and_fetch_success(self) -> None:
        html = b"<!doctype html><html><head><title>Python Docs</title></head><body><p>Hello</p></body></html>"
        session = _FakeSession(lambda url, **kw: _FakeResponse(status_code=200, body=html))

        res = source_fetcher.fetch_source(
            "https://docs.python.org/3/",
            # pyrefly: ignore[bad-argument-type]
            session=session,
            backoff_seconds=0.0,
            resolve_ips=_public_dns,
        )
        self.assertEqual(res.http_status, 200)
        self.assertEqual(res.content_type, "text/html")
        self.assertIn("Python Docs", res.content)

    # 2. Invalid URLs (malformed, file://, javascript:, localhost, private IP)
    def test_invalid_and_disallowed_urls_rejected(self) -> None:
        bad_urls = [
            "",
            "not-a-url",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "http://localhost:8000/secret",
            "http://127.0.0.1/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://192.168.1.10/internal",
            "https://user:pass@docs.python.org/3/",
        ]
        for bad in bad_urls:
            with self.subTest(url=bad):
                with self.assertRaises(source_fetcher.SourceFetchError):
                    source_fetcher.validate_source_url(bad, resolve_ips=_public_dns)

    # 3. URL returning HTTP 404 (no retries on 404)
    def test_http_404_not_retried(self) -> None:
        session = _FakeSession(
            lambda url, **kw: _FakeResponse(status_code=404, reason="Not Found", body=b"Not Found")
        )
        with self.assertRaises(source_fetcher.SourceFetchError) as ctx:
            source_fetcher.fetch_source(
                "https://docs.python.org/3/missing",
                # pyrefly: ignore[bad-argument-type]
                session=session,
                max_retries=2,
                backoff_seconds=0.0,
                resolve_ips=_public_dns,
            )
        self.assertIn("404", str(ctx.exception))
        self.assertEqual(len(session.calls), 1)

    # 4. Server timeout (retried up to max_retries then fails)
    def test_server_timeout(self) -> None:
        def timeout_handler(url, **kw):
            raise requests.Timeout("read timed out")

        session = _FakeSession(timeout_handler)
        with self.assertRaises(source_fetcher.SourceFetchError) as ctx:
            source_fetcher.fetch_source(
                "https://docs.python.org/3/",
                # pyrefly: ignore[bad-argument-type]
                session=session,
                timeout=2.0,
                max_retries=1,
                backoff_seconds=0.0,
                resolve_ips=_public_dns,
            )
        self.assertIn("timed out", str(ctx.exception).lower())
        self.assertEqual(len(session.calls), 2)

    # 5. Network connection failure
    def test_network_connection_failure(self) -> None:
        def conn_err_handler(url, **kw):
            raise requests.ConnectionError("connection refused")

        session = _FakeSession(conn_err_handler)
        with self.assertRaises(source_fetcher.SourceFetchError) as ctx:
            source_fetcher.fetch_source(
                "https://docs.python.org/3/",
                # pyrefly: ignore[bad-argument-type]
                session=session,
                max_retries=1,
                backoff_seconds=0.0,
                resolve_ips=_public_dns,
            )
        self.assertIn("connection error", str(ctx.exception).lower())
        self.assertEqual(len(session.calls), 2)

    # 6. Unsupported content type
    def test_unsupported_content_type(self) -> None:
        session = _FakeSession(
            lambda url, **kw: _FakeResponse(
                status_code=200,
                headers={"Content-Type": "application/pdf"},
                body=b"%PDF-1.4",
            )
        )
        with self.assertRaises(source_fetcher.SourceFetchError) as ctx:
            source_fetcher.fetch_source(
                "https://docs.python.org/3/doc.pdf",
                # pyrefly: ignore[bad-argument-type]
                session=session,
                backoff_seconds=0.0,
                resolve_ips=_public_dns,
            )
        self.assertIn("unsupported content type", str(ctx.exception).lower())

    # 7. Response exceeding configured size limit (both Content-Length and streaming)
    def test_oversized_response_rejected(self) -> None:
        session_header = _FakeSession(
            lambda url, **kw: _FakeResponse(
                status_code=200,
                headers={"Content-Type": "text/html", "Content-Length": "5000"},
                body=b"<html></html>",
            )
        )
        with self.assertRaises(source_fetcher.SourceFetchError) as ctx:
            source_fetcher.fetch_source(
                "https://docs.python.org/3/",
                # pyrefly: ignore[bad-argument-type]
                session=session_header,
                max_bytes=1024,
                backoff_seconds=0.0,
                resolve_ips=_public_dns,
            )
        self.assertIn("exceeds limit", str(ctx.exception).lower())

        session_stream = _FakeSession(
            lambda url, **kw: _FakeResponse(
                status_code=200,
                headers={"Content-Type": "text/html"},
                chunks=[b"a" * 600, b"b" * 600],
            )
        )
        with self.assertRaises(source_fetcher.SourceFetchError) as ctx2:
            source_fetcher.fetch_source(
                "https://docs.python.org/3/",
                # pyrefly: ignore[bad-argument-type]
                session=session_stream,
                max_bytes=1024,
                backoff_seconds=0.0,
                resolve_ips=_public_dns,
            )
        self.assertIn("exceeded limit", str(ctx2.exception).lower())

    # 8. Redirect to private or localhost address blocked before fetching target
    def test_redirect_to_private_or_localhost_blocked(self) -> None:
        for target in (
            "http://127.0.0.1/internal",
            "http://localhost:8080/admin",
            "http://10.0.0.5/secret",
            "file:///etc/passwd",
        ):
            with self.subTest(redirect_target=target):
                session = _FakeSession(
                    lambda url, **kw: _FakeResponse(
                        status_code=302,
                        headers={"Location": target},
                        body=b"",
                    )
                )
                with self.assertRaises(source_fetcher.SourceFetchError):
                    source_fetcher.fetch_source(
                        "https://docs.python.org/redirect",
                        # pyrefly: ignore[bad-argument-type]
                        session=session,
                        backoff_seconds=0.0,
                        resolve_ips=_public_dns,
                    )
                self.assertEqual(len(session.calls), 1)

    # 9. Successfully downloaded HTML file + metadata + SHA-256 hash
    def test_save_raw_html_atomic_and_metadata(self) -> None:
        raw_html = "<!doctype html><html><body><h1>Guide</h1><p>UTF-8 \u2713</p></body></html>"
        db = _InMemoryDB(
            [
                {
                    "id": 1,
                    "title": "Python Documentation",
                    "url_or_path": "https://docs.python.org/3/",
                    "source_type": "link",
                    "language": "Python",
                    "status": "pending",
                    "added_at": "2026-12-03T22:59:00+05:30",
                    "processed_at": None,
                    "error_message": None,
                    "content_hash": None,
                }
            ]
        )
        session = _FakeSession(
            lambda url, **kw: _FakeResponse(status_code=200, body=raw_html.encode("utf-8"))
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            storage_dir = Path(tmpdir)
            result = source_fetcher.process_source(
                db,  # type: ignore[arg-type]
                db.rows[0],
                storage_dir=storage_dir,
                # pyrefly: ignore[bad-argument-type]
                session=session,
                backoff_seconds=0.0,
                resolve_ips=_public_dns,
            )

            self.assertEqual(result.status, "processing")
            html_file = storage_dir / "source_1.html"
            meta_file = storage_dir / "source_1.meta.json"
            self.assertTrue(html_file.exists())
            self.assertTrue(meta_file.exists())
            self.assertEqual(html_file.read_text(encoding="utf-8"), raw_html)

            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            self.assertEqual(meta["source_id"], 1)
            self.assertEqual(meta["http_status"], 200)
            self.assertEqual(meta["content_hash"], source_fetcher.calculate_content_hash(raw_html))
            self.assertEqual(db.rows[0]["status"], "processing")
            self.assertEqual(db.rows[0]["content_hash"], meta["content_hash"])
            self.assertIsNone(db.rows[0]["processed_at"])

    # 10 & 12. Batch continues when one source fails, and already-processing sources are skipped
    def test_batch_isolation_and_skips_processing_sources(self) -> None:
        db = _InMemoryDB(
            [
                {
                    "id": 1,
                    "title": "Already Processing",
                    "url_or_path": "https://docs.python.org/already",
                    "source_type": "link",
                    "language": "Python",
                    "status": "processing",
                    "added_at": "2026-12-03T22:59:00+05:30",
                    "processed_at": None,
                    "error_message": None,
                    "content_hash": None,
                },
                {
                    "id": 2,
                    "title": "Broken Source",
                    "url_or_path": "https://docs.python.org/404",
                    "source_type": "link",
                    "language": "Python",
                    "status": "pending",
                    "added_at": "2026-12-03T22:59:00+05:30",
                    "processed_at": None,
                    "error_message": None,
                    "content_hash": None,
                },
                {
                    "id": 3,
                    "title": "Healthy Source",
                    "url_or_path": "https://docs.python.org/ok",
                    "source_type": "link",
                    "language": "Python",
                    "status": "pending",
                    "added_at": "2026-12-03T22:59:00+05:30",
                    "processed_at": None,
                    "error_message": None,
                    "content_hash": None,
                },
            ]
        )

        def router(url, **kw):
            if url.endswith("/404"):
                return _FakeResponse(status_code=404, reason="Not Found", body=b"missing")
            return _FakeResponse(status_code=200, body=b"<html><body>OK</body></html>")

        session = _FakeSession(router)
        claimed = source_fetcher.claim_pending_sources(db, limit=10)  # type: ignore[arg-type]
        self.assertEqual([r["id"] for r in claimed], [2, 3])

        with tempfile.TemporaryDirectory() as tmpdir:
            results = [
                source_fetcher.process_source(
                    db,  # type: ignore[arg-type]
                    src,
                    storage_dir=Path(tmpdir),
                    # pyrefly: ignore[bad-argument-type]
                    session=session,
                    backoff_seconds=0.0,
                    resolve_ips=_public_dns,
                    mark_processing_if_pending=False,
                )
                for src in claimed
            ]

        self.assertEqual([r.status for r in results], ["failed", "processing"])
        self.assertEqual(db.rows[0]["status"], "processing")
        self.assertEqual(db.rows[1]["status"], "failed")
        self.assertIn("404", db.rows[1]["error_message"])
        self.assertEqual(db.rows[2]["status"], "processing")

        # Re-claiming finds no remaining pending sources
        second_claim = source_fetcher.claim_pending_sources(db, limit=10)  # type: ignore[arg-type]
        self.assertEqual(second_claim, [])

    # 11. Re-running ingestion with CSV sync does not duplicate source records
    def test_rerun_ingestion_does_not_duplicate_sources(self) -> None:
        db = _InMemoryDB()
        sample_records = [
            {
                "title": "Python Documentation",
                "url_or_path": "https://docs.python.org/3/",
                "source_type": "link",
                "language": "Python",
                "status": "pending",
                "added_at": "2026-12-03T22:59:00+05:30",
            }
        ]
        ins1, skip1 = source_registry.register_sources(db, sample_records)  # type: ignore[arg-type]
        ins2, skip2 = source_registry.register_sources(db, sample_records)  # type: ignore[arg-type]
        self.assertEqual((ins1, skip1), (1, 0))
        self.assertEqual((ins2, skip2), (0, 1))
        self.assertEqual(len(db.rows), 1)

        with tempfile.TemporaryDirectory() as tmpdir:
            with (
                patch.object(run_ingestion, "get_connection", return_value=db),
                patch.object(run_ingestion, "init_schema"),
                patch.object(run_ingestion, "load_env"),
                patch.object(source_fetcher, "RAW_STORAGE_DIR", Path(tmpdir)),
                patch.object(source_fetcher, "_default_resolve_host_ips", _public_dns),
                patch.object(
                    run_ingestion.requests.Session,
                    "get",
                    return_value=_FakeResponse(status_code=200, body=b"<html><body>Hi</body></html>"),
                ),
            ):
                first = run_ingestion.run_ingestion_batch(sync_mode="smoke", stage="fetch")
                second = run_ingestion.run_ingestion_batch(sync_mode="smoke", stage="fetch")

        self.assertEqual(first["claimed"], 3)
        self.assertEqual(first["succeeded"], 3)
        self.assertEqual(second["claimed"], 0)
        self.assertEqual(second["succeeded"], 0)
        self.assertEqual(len(db.rows), 3)
        urls = [r["url_or_path"] for r in db.rows]
        self.assertEqual(len(urls), len(set(urls)))


if __name__ == "__main__":
    unittest.main()
