"""Tests for Milestone 5 Agent Summarizer orchestration and run_ingestion integration."""

from __future__ import annotations

import ipaddress
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent import content_extractor, run_ingestion, source_fetcher, summarizer, text_chunker
from llm.base import BaseLLMProvider, LLMTimeoutError, LLMUnavailableError


class _MockProvider(BaseLLMProvider):
    def __init__(self, responder) -> None:
        self.provider_name = "ollama"
        self.model_name = "llama3.2"
        self._responder = responder
        self.calls: list[str] = []

    def generate(self, prompt: str, *, system_prompt: str | None = None, format_json: bool = False) -> str:
        self.calls.append(prompt)
        return self._responder(prompt, len(self.calls))

    def health_check(self) -> bool:
        return True


def _public_dns(_hostname: str, _port: int):
    return [ipaddress.ip_address("93.184.216.34")]


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.status_code = 200
        self._body = body
        self.headers = {"Content-Type": "text/html; charset=utf-8"}
        self.reason = "OK"
        self.encoding = "utf-8"

    def iter_content(self, chunk_size: int = 65536):
        yield self._body

    def close(self) -> None:
        pass


class _FakeCursor:
    def __init__(self, db: "_FakeDB") -> None:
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
        if "WHERE status = 'processing'" in norm:
            # pyrefly: ignore[bad-index]
            limit = int(params[0])
            self._rows = [
                dict(r) for r in sorted(self.db.rows, key=lambda x: x["id"]) if r["status"] == "processing"
            ][:limit]
            return
        if "FROM sources ORDER BY id ASC" in norm:
            self._rows = [dict(r) for r in sorted(self.db.rows, key=lambda x: x["id"])]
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
        raise NotImplementedError(f"Unhandled SQL in fake DB: {norm}")

    def fetchall(self):
        return list(self._rows)


class _FakeDB:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = [dict(r) for r in rows]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def cursor(self, row_factory=None):
        return _FakeCursor(self)

    def commit(self) -> None:
        pass


def _write_chunks_file(chunks_dir: Path, source_id: int, num_chunks: int, *, output_language: str | None = None) -> None:
    chunks_dir.mkdir(parents=True, exist_ok=True)
    source_meta = {
        "source_id": source_id,
        "title": f"Source {source_id}",
        "extracted_title": f"Extracted Title {source_id}",
        "original_url_or_path": f"https://example.com/{source_id}",
        "source_type": "link",
        "language": "Python",
    }
    if output_language:
        source_meta["output_language"] = output_language

    chunks = [
        {
            "source_id": source_id,
            "chunk_index": idx,
            "chunk_text": f"Educational content for source {source_id} chunk {idx}.",
            "section_title": f"Section {idx}",
            "word_count": 8,
            "character_count": 48,
            "start_offset": idx * 50,
            "end_offset": idx * 50 + 48,
            "is_code": False,
            "created_at": "2026-12-08T00:00:00+00:00",
        }
        for idx in range(num_chunks)
    ]
    (chunks_dir / f"source_{source_id}.chunks.json").write_text(
        json.dumps({"source": source_meta, "chunk_count": num_chunks, "chunks": chunks}),
        encoding="utf-8",
    )


class AgentSummarizerTests(unittest.TestCase):
    # 7 & 11. Multiple chunks + correct source and chunk mapping + keeps DB status processing
    def test_multi_chunk_summarization_preserves_mapping_and_processing_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chk_dir = Path(tmp) / "chunks"
            sum_dir = Path(tmp) / "summaries"
            _write_chunks_file(chk_dir, source_id=4, num_chunks=3)

            db = _FakeDB(
                [{"id": 4, "title": "Python Docs", "url_or_path": "u", "source_type": "link", "status": "processing"}]
            )

            def respond(prompt: str, call_num: int) -> str:
                return json.dumps(
                    {
                        "summary": f"Summary {call_num} covering educational concepts accurately.",
                        "key_concepts": [f"concept_{call_num}"],
                        "important_terms": [f"term_{call_num}"],
                    }
                )

            provider = _MockProvider(respond)
            res = summarizer.summarize_source(
                db.rows[0],
                conn=db,  # type: ignore[arg-type]
                chunks_dir=chk_dir,
                summaries_dir=sum_dir,
                provider=provider,
            )

            self.assertEqual(res.summary_status, "success")
            self.assertEqual(res.total_chunks, 3)
            self.assertEqual(res.succeeded_chunks, 3)
            self.assertEqual(res.failed_chunks, 0)
            self.assertEqual(db.rows[0]["status"], "processing")

            saved = json.loads(Path(res.summaries_file_path or "").read_text(encoding="utf-8"))
            self.assertEqual(saved["source"]["source_id"], 4)
            self.assertEqual(saved["source"]["programming_language"], "Python")
            self.assertEqual(saved["source"]["language"], "English")
            self.assertEqual([s["chunk_index"] for s in saved["summaries"]], [0, 1, 2])
            self.assertTrue(all(s["source_id"] == 4 and s["status"] == "success" for s in saved["summaries"]))

    # 8. Partial chunk failures tracked per chunk and retried cleanly without repeating succeeded chunks
    def test_partial_chunk_failure_and_resume_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chk_dir = Path(tmp) / "chunks"
            sum_dir = Path(tmp) / "summaries"
            _write_chunks_file(chk_dir, source_id=5, num_chunks=2)

            db = _FakeDB(
                [{"id": 5, "title": "Partial Test", "url_or_path": "u", "source_type": "link", "status": "processing"}]
            )

            def fail_second(prompt: str, call_num: int) -> str:
                if call_num == 2:
                    raise LLMTimeoutError("chunk 1 timed out")
                return json.dumps(
                    {
                        "summary": "Chunk 0 summary succeeded cleanly.",
                        "key_concepts": ["c0"],
                        "important_terms": ["t0"],
                    }
                )

            first = summarizer.summarize_source(
                db.rows[0],
                conn=db,  # type: ignore[arg-type]
                chunks_dir=chk_dir,
                summaries_dir=sum_dir,
                provider=_MockProvider(fail_second),
            )

            self.assertEqual(first.summary_status, "partial_failure")
            self.assertEqual(first.succeeded_chunks, 1)
            self.assertEqual(first.failed_chunks, 1)
            self.assertEqual(db.rows[0]["status"], "failed")
            self.assertFalse(summarizer.is_already_summarized(5, chunks_dir=chk_dir, summaries_dir=sum_dir))

            # Retry without force_summarize: chunk 0 is reused, only chunk 1 calls LLM
            retry_provider = _MockProvider(
                lambda p, n: json.dumps(
                    {
                        "summary": "Chunk 1 summary recovered on retry.",
                        "key_concepts": ["c1"],
                        "important_terms": ["t1"],
                    }
                )
            )
            db.rows[0]["status"] = "processing"
            second = summarizer.summarize_source(
                db.rows[0],
                conn=db,  # type: ignore[arg-type]
                chunks_dir=chk_dir,
                summaries_dir=sum_dir,
                provider=retry_provider,
            )

            self.assertEqual(second.summary_status, "success")
            self.assertEqual(second.skipped_chunks, 1)
            self.assertEqual(len(retry_provider.calls), 1)
            self.assertEqual(db.rows[0]["status"], "processing")

    # 9 & 10. Idempotency and --force-summarize via run_ingestion
    def test_idempotency_and_force_summarize_cli_stage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chk_dir = Path(tmp) / "chunks"
            sum_dir = Path(tmp) / "summaries"
            _write_chunks_file(chk_dir, source_id=1, num_chunks=2)

            db = _FakeDB(
                [{"id": 1, "title": "Python Docs", "url_or_path": "u", "source_type": "link", "status": "processing"}]
            )
            provider = _MockProvider(
                lambda p, n: json.dumps(
                    {
                        "summary": f"Grounded educational summary #{n}.",
                        "key_concepts": ["concept"],
                        "important_terms": ["term"],
                    }
                )
            )

            with (
                patch.object(run_ingestion, "get_connection", return_value=db),
                patch.object(run_ingestion, "init_schema"),
                patch.object(run_ingestion, "load_env"),
                patch.object(text_chunker, "CHUNKS_STORAGE_DIR", chk_dir),
                patch.object(summarizer, "CHUNKS_STORAGE_DIR", chk_dir),
                patch.object(summarizer, "SUMMARIES_STORAGE_DIR", sum_dir),
                patch.object(summarizer, "create_llm_provider", return_value=provider),
            ):
                first_run = run_ingestion.run_ingestion_batch(stage="summarize", source_id=1)
                self.assertEqual(first_run["summarize_succeeded"], 1)
                self.assertEqual(len(provider.calls), 2)

                second_run = run_ingestion.run_ingestion_batch(stage="summarize", source_id=1)
                self.assertEqual(second_run["summarize_skipped"], 1)
                self.assertEqual(second_run["summarize_attempted"], 0)
                self.assertEqual(len(provider.calls), 2)

                forced_run = run_ingestion.run_ingestion_batch(
                    stage="summarize", source_id=1, force_summarize=True
                )
                self.assertEqual(forced_run["summarize_succeeded"], 1)
                self.assertEqual(len(provider.calls), 4)

    # 5 & Missing chunks error handling
    def test_missing_chunks_and_unavailable_model_fail_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chk_dir = Path(tmp) / "chunks"
            sum_dir = Path(tmp) / "summaries"
            chk_dir.mkdir()

            db = _FakeDB(
                [
                    {"id": 1, "title": "No Chunks", "url_or_path": "u1", "source_type": "link", "status": "processing"},
                    {"id": 2, "title": "Has Chunks", "url_or_path": "u2", "source_type": "link", "status": "processing"},
                ]
            )
            _write_chunks_file(chk_dir, source_id=2, num_chunks=1)

            res1 = summarizer.summarize_source(
                db.rows[0],
                conn=db,  # type: ignore[arg-type]
                chunks_dir=chk_dir,
                summaries_dir=sum_dir,
            )
            self.assertEqual(res1.summary_status, "failed")
            self.assertEqual(db.rows[0]["status"], "failed")

            def down_provider(prompt: str, call_num: int) -> str:
                raise LLMUnavailableError("Ollama unavailable")

            res2 = summarizer.summarize_source(
                db.rows[1],
                conn=db,  # type: ignore[arg-type]
                chunks_dir=chk_dir,
                summaries_dir=sum_dir,
                provider=_MockProvider(down_provider),
            )
            self.assertEqual(res2.summary_status, "failed")
            self.assertEqual(db.rows[1]["status"], "failed")
            self.assertIn("Ollama unavailable", res2.error_message or "")

    # 12. Language preservation through agent -> llm
    def test_language_preservation_in_agent_summarizer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chk_dir = Path(tmp) / "chunks"
            sum_dir = Path(tmp) / "summaries"
            _write_chunks_file(chk_dir, source_id=6, num_chunks=1, output_language="French")

            provider = _MockProvider(
                lambda p, n: json.dumps(
                    {
                        "summary": "Les fonctions Python utilisent le mot-cle def.",
                        "key_concepts": ["fonctions"],
                        "important_terms": ["def"],
                    }
                )
            )
            res = summarizer.summarize_source(
                {"id": 6, "title": "Docs FR", "url_or_path": "u", "source_type": "link"},
                chunks_dir=chk_dir,
                summaries_dir=sum_dir,
                provider=provider,
            )
            self.assertEqual(res.summary_status, "success")
            saved = json.loads(Path(res.summaries_file_path or "").read_text(encoding="utf-8"))
            self.assertEqual(saved["source"]["language"], "French")
            self.assertEqual(saved["summaries"][0]["language"], "French")

    # End-to-end FETCH -> EXTRACT -> CHUNK -> SUMMARIZE integration
    def test_full_pipeline_fetch_extract_chunk_summarize(self) -> None:
        html = (
            "<html><head><title>Full Pipeline</title></head><body><main>"
            "<h1>Python Tuples</h1>"
            "<p>Tuples in Python are immutable ordered sequences created using parentheses or commas.</p>"
            "</main></body></html>"
        ).encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            ext_dir = Path(tmp) / "extracted"
            chk_dir = Path(tmp) / "chunks"
            sum_dir = Path(tmp) / "summaries"

            db = _FakeDB(
                [
                    {
                        "id": 1,
                        "title": "Tuple Guide",
                        "url_or_path": "https://docs.python.org/3/tuples",
                        "source_type": "link",
                        "language": "Python",
                        "status": "pending",
                        "added_at": "2026-12-08T00:00:00+00:00",
                        "content_hash": None,
                    }
                ]
            )
            provider = _MockProvider(
                lambda p, n: json.dumps(
                    {
                        "summary": "Python tuples are immutable ordered sequences.",
                        "key_concepts": ["immutability", "tuples"],
                        "important_terms": ["tuple"],
                    }
                )
            )

            with (
                patch.object(run_ingestion, "get_connection", return_value=db),
                patch.object(run_ingestion, "init_schema"),
                patch.object(run_ingestion, "load_env"),
                patch.object(source_fetcher, "RAW_STORAGE_DIR", raw_dir),
                patch.object(source_fetcher, "_default_resolve_host_ips", _public_dns),
                patch.object(content_extractor, "RAW_STORAGE_DIR", raw_dir),
                patch.object(content_extractor, "EXTRACTED_STORAGE_DIR", ext_dir),
                patch.object(text_chunker, "EXTRACTED_STORAGE_DIR", ext_dir),
                patch.object(text_chunker, "CHUNKS_STORAGE_DIR", chk_dir),
                patch.object(summarizer, "CHUNKS_STORAGE_DIR", chk_dir),
                patch.object(summarizer, "SUMMARIES_STORAGE_DIR", sum_dir),
                patch.object(summarizer, "create_llm_provider", return_value=provider),
                patch.object(
                    run_ingestion.requests.Session,
                    "get",
                    side_effect=lambda url, **kw: _FakeResponse(html),
                ),
            ):
                summary_f = run_ingestion.run_ingestion_batch(stage="fetch")
                summary_e = run_ingestion.run_ingestion_batch(stage="extract")
                summary_c = run_ingestion.run_ingestion_batch(stage="chunk")
                summary_s = run_ingestion.run_ingestion_batch(stage="summarize")

            self.assertEqual(summary_f["succeeded"], 1)
            self.assertEqual(summary_e["extract_succeeded"], 1)
            self.assertEqual(summary_c["chunk_succeeded"], 1)
            self.assertEqual(summary_s["summarize_succeeded"], 1)
            self.assertEqual(db.rows[0]["status"], "processing")
            self.assertTrue((sum_dir / "source_1.summaries.json").exists())

    def test_gemini_provider_metadata_and_idempotent_summarize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chk_dir = Path(tmp) / "chunks"
            sum_dir = Path(tmp) / "summaries"
            _write_chunks_file(chk_dir, source_id=1, num_chunks=2)

            provider = _MockProvider(
                lambda p, n: json.dumps(
                    {
                        "summary": f"Gemini Flash grounded summary #{n}.",
                        "key_concepts": ["gemini", "summarization"],
                        "important_terms": ["flash"],
                    }
                )
            )
            provider.provider_name = "gemini"
            provider.model_name = "gemini-3.8-flash"

            source_row = {"id": 1, "title": "Python Documentation", "url_or_path": "u", "source_type": "link"}
            first = summarizer.summarize_source(
                source_row,
                chunks_dir=chk_dir,
                summaries_dir=sum_dir,
                provider=provider,
            )
            self.assertEqual(first.summary_status, "success")
            self.assertEqual(first.succeeded_chunks, 2)
            saved = json.loads(Path(first.summaries_file_path or "").read_text(encoding="utf-8"))
            self.assertEqual(saved["llm"], {"provider": "gemini", "model": "gemini-3.8-flash"})
            self.assertTrue(all(s["provider"] == "gemini" and s["model"] == "gemini-3.8-flash" for s in saved["summaries"]))

            # Subsequent rerun skips already succeeded chunks idempotently
            second = summarizer.summarize_source(
                source_row,
                chunks_dir=chk_dir,
                summaries_dir=sum_dir,
                provider=provider,
            )
            self.assertEqual(second.skipped_chunks, 2)
            self.assertEqual(len(provider.calls), 2)

    def test_local_only_summarize_touches_zero_database_connections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chk_dir = Path(tmp) / "chunks"
            sum_dir = Path(tmp) / "summaries"
            _write_chunks_file(chk_dir, source_id=2, num_chunks=2)

            provider = _MockProvider(
                lambda p, n: json.dumps(
                    {
                        "summary": f"Local-only Gemini summary #{n}.",
                        "key_concepts": ["local_only"],
                        "important_terms": ["chunk"],
                    }
                )
            )
            provider.provider_name = "gemini"
            provider.model_name = "gemini-3.8-flash"

            with (
                patch.object(
                    run_ingestion,
                    "get_connection",
                    side_effect=AssertionError("Neon connection must not be called in local-only mode!"),
                ),
                patch.object(text_chunker, "CHUNKS_STORAGE_DIR", chk_dir),
                patch.object(summarizer, "CHUNKS_STORAGE_DIR", chk_dir),
                patch.object(summarizer, "SUMMARIES_STORAGE_DIR", sum_dir),
                patch.object(summarizer, "create_llm_provider", return_value=provider),
            ):
                result = run_ingestion.run_ingestion_batch(
                    stage="summarize",
                    source_id=2,
                    local_only=True,
                )

            self.assertEqual(result["summarize_succeeded"], 1)
            self.assertEqual(result["all_rows"], [])
            out_file = sum_dir / "source_2.summaries.json"
            self.assertTrue(out_file.exists())
            saved = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["llm"], {"provider": "gemini", "model": "gemini-3.8-flash"})
            self.assertEqual(saved["succeeded_chunks"], 2)

            for bad_stage in ("fetch", "store", "all"):
                with self.assertRaises(ValueError):
                    run_ingestion.run_ingestion_batch(stage=bad_stage, local_only=True)


if __name__ == "__main__":
    unittest.main()
