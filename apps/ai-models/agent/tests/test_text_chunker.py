"""Tests for Milestone 4 Text Chunker covering hierarchical splitting, overlap, storage, and CLI integration."""

from __future__ import annotations

import ipaddress
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent import content_extractor, run_ingestion, source_fetcher, text_chunker


def _words(prefix: str, count: int) -> str:
    return " ".join(f"{prefix}{i}" for i in range(1, count + 1))


def _sentences(prefix: str, sentence_count: int, words_per_sentence: int = 12) -> str:
    parts = []
    for s in range(1, sentence_count + 1):
        body = " ".join(f"{prefix}s{s}w{w}" for w in range(1, words_per_sentence + 1))
        parts.append(f"Sentence {body}.")
    return " ".join(parts)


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


class TextChunkerTests(unittest.TestCase):
    # 1. Small document produces one chunk
    def test_small_document_produces_single_chunk(self) -> None:
        text = "# Python Intro\n\nPython is an interpreted high-level programming language."
        chunks = text_chunker.chunk_text_content(text, source_id=1, default_title="Python Intro")
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].chunk_index, 0)
        self.assertEqual(chunks[0].section_title, "Python Intro")
        self.assertEqual(text[chunks[0].start_offset : chunks[0].end_offset], chunks[0].chunk_text)

    # 2, 4, 13, 14. Large document produces multiple chunks respecting paragraph boundaries, indices, offsets, word counts
    def test_large_document_respects_paragraphs_indices_offsets_and_word_counts(self) -> None:
        p1 = _words("alpha", 120)
        p2 = _words("beta", 120)
        p3 = _words("gamma", 120)
        text = f"# Large Guide\n\n{p1}\n\n{p2}\n\n{p3}"
        cfg = text_chunker.ChunkConfig(target_words=200, max_words=260, min_words=50, overlap_words=40)

        chunks = text_chunker.chunk_text_content(text, source_id=7, config=cfg)
        self.assertGreaterEqual(len(chunks), 2)
        for idx, chunk in enumerate(chunks):
            self.assertEqual(chunk.source_id, 7)
            self.assertEqual(chunk.chunk_index, idx)
            self.assertEqual(chunk.word_count, text_chunker.count_words(chunk.chunk_text))
            self.assertEqual(chunk.character_count, len(chunk.chunk_text))
            self.assertEqual(text[chunk.start_offset : chunk.end_offset], chunk.chunk_text)
            self.assertLessEqual(chunk.word_count, cfg.max_words)

    # 3 & 10. Heading & section context preserved; small final sections retained
    def test_section_context_preserved_and_small_final_section_retained(self) -> None:
        sec1_body = _words("functions", 150)
        sec2_body = _words("summary", 25)  # smaller than min_words=100
        text = f"## Functions\n\n{sec1_body}\n\n## Summary\n\n{sec2_body}"
        cfg = text_chunker.ChunkConfig(target_words=800, max_words=1000, min_words=100, overlap_words=50)

        chunks = text_chunker.chunk_text_content(text, source_id=2, config=cfg)
        self.assertEqual(len(chunks), 2)
        self.assertEqual(chunks[0].section_title, "Functions")
        self.assertEqual(chunks[1].section_title, "Summary")
        self.assertIn("summary1", chunks[1].chunk_text)
        self.assertNotIn("functions1", chunks[1].chunk_text)

    # 5. Sentence splitting works for oversized paragraphs
    def test_oversized_paragraph_splits_on_sentence_boundaries(self) -> None:
        long_para = _sentences("sent", sentence_count=15, words_per_sentence=10)  # ~165 words
        text = f"# Long Section\n\n{long_para}"
        cfg = text_chunker.ChunkConfig(target_words=70, max_words=90, min_words=20, overlap_words=15)

        chunks = text_chunker.chunk_text_content(text, source_id=3, config=cfg)
        self.assertGreaterEqual(len(chunks), 2)
        for chunk in chunks:
            self.assertLessEqual(chunk.word_count, cfg.max_words)
            self.assertEqual(text[chunk.start_offset : chunk.end_offset], chunk.chunk_text)
        # First chunk should end cleanly at a sentence period
        self.assertTrue(chunks[0].chunk_text.endswith("."))

    # 6 & 7. Markdown code fences are preserved and not unnecessarily split
    def test_code_blocks_preserved_intact(self) -> None:
        intro = _words("intro", 70)
        code_block = "```python\ndef greet(name):\n    for i in range(3):\n        print(f'Hello {name} {i}')\n```"
        outro = _words("outro", 70)
        text = f"# Code Tutorial\n\n{intro}\n\n{code_block}\n\n{outro}"
        cfg = text_chunker.ChunkConfig(target_words=90, max_words=140, min_words=30, overlap_words=10)

        chunks = text_chunker.chunk_text_content(text, source_id=4, config=cfg)
        code_chunks = [c for c in chunks if c.is_code]
        self.assertEqual(len(code_chunks), 1)
        self.assertIn(code_block, code_chunks[0].chunk_text)

    # 8. Very large code block fallback splits cleanly and marks chunks is_code=True
    def test_very_large_code_block_fallback(self) -> None:
        code_lines = "\n".join(f"x_{i} = {i} + {i + 1} + {i + 2}" for i in range(1, 55))
        text = f"# Big Code\n\n```python\n{code_lines}\n```"
        cfg = text_chunker.ChunkConfig(target_words=60, max_words=80, min_words=10, overlap_words=10)

        chunks = text_chunker.chunk_text_content(text, source_id=5, config=cfg)
        self.assertGreaterEqual(len(chunks), 2)
        for chunk in chunks:
            self.assertTrue(chunk.is_code)
            self.assertLessEqual(chunk.word_count, cfg.max_words)
            self.assertEqual(text[chunk.start_offset : chunk.end_offset], chunk.chunk_text)

    # 9. Overlap works correctly without creating duplicate-only chunks
    def test_overlap_repeats_trailing_context_and_advances(self) -> None:
        paras = [_words(f"p{i}_w", 45) for i in range(1, 5)]
        text = "# Overlap Test\n\n" + "\n\n".join(paras)
        cfg = text_chunker.ChunkConfig(target_words=100, max_words=130, min_words=30, overlap_words=35)

        chunks = text_chunker.chunk_text_content(text, source_id=6, config=cfg)
        self.assertGreaterEqual(len(chunks), 2)
        for prev_c, next_c in zip(chunks, chunks[1:]):
            self.assertLess(next_c.start_offset, prev_c.end_offset)
            self.assertGreater(next_c.end_offset, prev_c.end_offset)
            overlap_slice = text[next_c.start_offset : prev_c.end_offset]
            self.assertGreater(text_chunker.count_words(overlap_slice), 0)

    # 11. Empty document is handled safely
    def test_empty_document_handled_safely(self) -> None:
        with self.assertRaises(text_chunker.ChunkingError):
            text_chunker.chunk_text_content("   \n\n  ", source_id=8)

        with tempfile.TemporaryDirectory() as tmp:
            ext_dir = Path(tmp) / "extracted"
            chk_dir = Path(tmp) / "chunks"
            ext_dir.mkdir()
            (ext_dir / "source_8.txt").write_text("   \n", encoding="utf-8")

            db = _FakeDB([{"id": 8, "title": "Empty", "url_or_path": "u", "source_type": "link", "status": "processing"}])
            res = text_chunker.chunk_source(
                db.rows[0],
                conn=db,  # type: ignore[arg-type]
                extracted_dir=ext_dir,
                chunks_dir=chk_dir,
            )
            self.assertEqual(res.chunk_status, "failed")
            self.assertEqual(db.rows[0]["status"], "failed")
            self.assertFalse((chk_dir / "source_8.chunks.json").exists())

    # 12 & 19. Missing extracted file marks failed and never marks processed
    def test_missing_extracted_file_marks_failed_not_processed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ext_dir = Path(tmp) / "extracted"
            chk_dir = Path(tmp) / "chunks"
            ext_dir.mkdir()
            db = _FakeDB([{"id": 9, "title": "Missing", "url_or_path": "u", "source_type": "link", "status": "processing"}])

            res = text_chunker.chunk_source(
                db.rows[0],
                conn=db,  # type: ignore[arg-type]
                extracted_dir=ext_dir,
                chunks_dir=chk_dir,
            )
            self.assertEqual(res.chunk_status, "failed")
            self.assertEqual(res.db_status, "failed")
            self.assertEqual(db.rows[0]["status"], "failed")
            self.assertIn("not found", (res.error_message or "").lower())

    # 15 & 17. JSON storage format is valid and re-running produces deterministic chunks
    def test_json_storage_format_and_deterministic_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ext_dir = Path(tmp) / "extracted"
            chk_dir = Path(tmp) / "chunks"
            ext_dir.mkdir()

            body = "# Determinism\n\n" + _words("token", 120)
            (ext_dir / "source_10.txt").write_text(body, encoding="utf-8")
            (ext_dir / "source_10.meta.json").write_text(
                json.dumps(
                    {
                        "source_id": 10,
                        "title": "Det Source",
                        "extracted_title": "Determinism",
                        "original_url_or_path": "https://example.com/det",
                        "source_type": "link",
                    }
                ),
                encoding="utf-8",
            )
            src = {"id": 10, "title": "Det Source", "url_or_path": "https://example.com/det", "source_type": "link", "language": "Python", "status": "processing"}
            fixed_ts = "2026-12-06T00:00:00+00:00"

            res1 = text_chunker.chunk_source(src, extracted_dir=ext_dir, chunks_dir=chk_dir, created_at=fixed_ts)
            raw_json_1 = Path(res1.chunks_file_path or "").read_text(encoding="utf-8")
            res2 = text_chunker.chunk_source(src, extracted_dir=ext_dir, chunks_dir=chk_dir, created_at=fixed_ts)
            raw_json_2 = Path(res2.chunks_file_path or "").read_text(encoding="utf-8")

            self.assertEqual(raw_json_1, raw_json_2)
            data = json.loads(raw_json_1)
            self.assertEqual(data["source"]["source_id"], 10)
            self.assertEqual(data["config"]["target_words"], 800)
            self.assertEqual(data["chunk_count"], len(data["chunks"]))
            self.assertEqual(data["chunks"][0]["chunk_index"], 0)

    # 16. Atomic storage preserves previous data if writing fails
    def test_atomic_write_preserves_previous_chunks_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ext_dir = Path(tmp) / "extracted"
            chk_dir = Path(tmp) / "chunks"
            ext_dir.mkdir()
            chk_dir.mkdir()

            (ext_dir / "source_11.txt").write_text("# Keep\n\n" + _words("keep", 50), encoding="utf-8")
            existing = chk_dir / "source_11.chunks.json"
            existing.write_text('{"chunk_count": 1, "chunks": ["previous"]}', encoding="utf-8")
            src = {"id": 11, "title": "Atomic", "url_or_path": "u", "source_type": "link", "status": "processing"}

            with patch("agent.text_chunker._atomic_write_text", side_effect=OSError("disk full")):
                res = text_chunker.chunk_source(src, extracted_dir=ext_dir, chunks_dir=chk_dir)

            self.assertEqual(res.chunk_status, "failed")
            self.assertEqual(existing.read_text(encoding="utf-8"), '{"chunk_count": 1, "chunks": ["previous"]}')

    # 18 & 20. Source-specific chunking and full FETCH -> EXTRACT -> CHUNK pipeline work together
    def test_ingestion_full_pipeline_and_source_specific_chunking(self) -> None:
        html = (
            "<html><head><title>Full Flow</title></head><body><main>"
            "<h1>Full Flow Guide</h1>"
            f"<p>{_words('concept', 60)}</p>"
            "<h2>Examples</h2>"
            "<pre><code>def add(a, b):\n    return a + b</code></pre>"
            "</main></body></html>"
        ).encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            ext_dir = Path(tmp) / "extracted"
            chk_dir = Path(tmp) / "chunks"

            db = _FakeDB(
                [
                    {
                        "id": 1,
                        "title": "Source One",
                        "url_or_path": "https://docs.python.org/3/",
                        "source_type": "link",
                        "language": "Python",
                        "status": "pending",
                        "added_at": "2026-12-06T00:00:00+00:00",
                        "content_hash": None,
                    },
                    {
                        "id": 2,
                        "title": "Source Two",
                        "url_or_path": "https://developer.mozilla.org/en-US/",
                        "source_type": "link",
                        "language": "JavaScript",
                        "status": "pending",
                        "added_at": "2026-12-06T00:00:00+00:00",
                        "content_hash": None,
                    },
                ]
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
                patch.object(
                    run_ingestion.requests.Session,
                    "get",
                    side_effect=lambda url, **kw: _FakeResponse(html),
                ),
            ):
                fetch_summary = run_ingestion.run_ingestion_batch(stage="fetch")
                extract_summary = run_ingestion.run_ingestion_batch(stage="extract")
                chunk_summary = run_ingestion.run_ingestion_batch(stage="chunk")
                self.assertEqual(fetch_summary["succeeded"], 2)
                self.assertEqual(extract_summary["extract_succeeded"], 2)
                self.assertEqual(chunk_summary["chunk_succeeded"], 2)
                self.assertEqual(db.rows[0]["status"], "processing")
                self.assertEqual(db.rows[1]["status"], "processing")
                self.assertTrue((raw_dir / "source_1.html").exists())
                self.assertTrue((ext_dir / "source_1.txt").exists())
                self.assertTrue((chk_dir / "source_1.chunks.json").exists())

                # Source-specific chunk run skips unless force_chunk=True
                skip_one = run_ingestion.run_ingestion_batch(stage="chunk", source_id=1)
                self.assertEqual(skip_one["chunk_skipped"], 1)
                self.assertEqual(skip_one["chunk_attempted"], 0)

                force_one = run_ingestion.run_ingestion_batch(stage="chunk", source_id=1, force_chunk=True)
                self.assertEqual(force_one["chunk_succeeded"], 1)
                self.assertEqual(force_one["chunk_attempted"], 1)
                self.assertEqual(db.rows[0]["status"], "processing")


if __name__ == "__main__":
    unittest.main()
