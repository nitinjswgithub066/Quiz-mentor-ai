"""Non-destructive tests for Milestone 6 database storage, migrations, and transactions."""

from __future__ import annotations

import copy
import ipaddress
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import psycopg

from agent import content_extractor, run_ingestion, source_fetcher, summarizer, text_chunker
from agent.database import content_store, migrations
from llm.base import BaseLLMProvider


class _MockLLMProvider(BaseLLMProvider):
    def __init__(self) -> None:
        self.provider_name = "ollama"
        self.model_name = "llama3.2"

    def generate(self, prompt: str, *, system_prompt: str | None = None, format_json: bool = False) -> str:
        return json.dumps(
            {
                "summary": "Python sets store unique unordered elements efficiently.",
                "key_concepts": ["sets", "uniqueness"],
                "important_terms": ["set"],
            }
        )

    def health_check(self) -> bool:
        return True


def _public_dns(_hostname: str, _port: int):
    return [ipaddress.ip_address("93.184.216.34")]


class _FakeHttpResponse:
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


class _TransactionCtx:
    def __init__(self, db: "_RelationalFakeDB") -> None:
        self.db = db
        self._snapshot = None

    def __enter__(self):
        self._snapshot = (
            copy.deepcopy(self.db.sources),
            copy.deepcopy(self.db.source_chunks),
            copy.deepcopy(self.db.source_summaries),
            copy.deepcopy(self.db.schema_migrations),
            self.db.next_chunk_id,
            self.db.next_summary_id,
        )
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None and self._snapshot is not None:
            (
                self.db.sources,
                self.db.source_chunks,
                self.db.source_summaries,
                self.db.schema_migrations,
                self.db.next_chunk_id,
                self.db.next_summary_id,
            ) = self._snapshot
            self.db.rollbacks += 1
        return False


class _RelationalFakeCursor:
    def __init__(self, db: "_RelationalFakeDB", row_factory=None) -> None:
        self.db = db
        self.row_factory = row_factory
        self._rows: list = []
        self._result_sets: list[list] = []
        self._rs_idx = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def _format_row(self, row_dict: dict, cols: list[str]):
        if self.row_factory is not None:
            return {c: row_dict.get(c) for c in cols}
        return tuple(row_dict.get(c) for c in cols)

    def execute(self, sql: str, params=()):
        self._result_sets = []
        self._rs_idx = 0
        norm = " ".join(sql.split())

        if norm.startswith("CREATE TABLE") or norm.startswith("CREATE INDEX") or "-- Milestone 6 Migration" in norm:
            self._rows = []
            return

        if norm.startswith("SELECT version, checksum FROM public.schema_migrations"):
            self._rows = [(k, v["checksum"]) for k, v in self.db.schema_migrations.items()]
            return

        if norm.startswith("INSERT INTO public.schema_migrations"):
            # pyrefly: ignore[bad-unpacking]
            version, checksum = params
            self.db.schema_migrations[version] = {"checksum": checksum}
            self._rows = []
            return

        if norm.startswith("SELECT id, title, status, processed_at FROM public.sources WHERE id = %s"):
            # pyrefly: ignore[bad-index]
            sid = int(params[0])
            found = [r for r in self.db.sources if r["id"] == sid]
            self._rows = [self._format_row(r, ["id", "title", "status", "processed_at"]) for r in found]
            return

        if norm.startswith("SELECT status FROM public.sources WHERE id = %s"):
            sid = int(params[0])
            self._rows = [(r["status"],) for r in self.db.sources if r["id"] == sid]
            return

        if norm.startswith("SELECT COUNT(*) FROM public.source_chunks WHERE source_id = %s"):
            sid = int(params[0])
            self._rows = [(sum(1 for c in self.db.source_chunks if c["source_id"] == sid),)]
            return

        if norm.startswith("SELECT COUNT(*) FROM public.source_summaries WHERE source_id = %s"):
            sid = int(params[0])
            self._rows = [
                (
                    sum(
                        1
                        for s in self.db.source_summaries
                        if s["source_id"] == sid and s["summary_status"] == "success"
                    ),
                )
            ]
            return

        if norm.startswith("UPDATE public.sources SET status = 'processed'"):
            sid = int(params[0])
            for r in self.db.sources:
                if r["id"] == sid:
                    r["status"] = "processed"
                    r["processed_at"] = r["processed_at"] or "2026-12-08T15:00:00+00:00"
                    r["error_message"] = None
            self._rows = []
            return

        if norm.startswith("UPDATE sources SET status = %s") or norm.startswith("UPDATE public.sources SET status = %s"):
            # pyrefly: ignore[bad-unpacking]
            status, error_message, content_hash, sid = params
            for r in self.db.sources:
                if r["id"] == sid:
                    r["status"] = status
                    r["error_message"] = error_message
                    if content_hash is not None:
                        r["content_hash"] = content_hash
            self._rows = []
            return

        if "WITH claimed AS" in norm:
            limit = int(params[0])
            claimed = [
                r for r in sorted(self.db.sources, key=lambda x: x["id"])
                if r["status"] == "pending" and r["source_type"] == "link"
            ][:limit]
            for r in claimed:
                r["status"] = "processing"
                r["error_message"] = None
            cols = ["id", "title", "url_or_path", "source_type", "language", "status", "added_at"]
            self._rows = [self._format_row(r, cols) for r in claimed]
            return

        if "WHERE status = ANY(%s)" in norm:
            # pyrefly: ignore[bad-unpacking]
            statuses, limit = params
            matched = [
                r for r in sorted(self.db.sources, key=lambda x: x["id"])
                if r["status"] in statuses
            ][: int(limit)]
            cols = ["id", "title", "url_or_path", "source_type", "language", "status", "added_at", "processed_at", "content_hash"]
            self._rows = [self._format_row(r, cols) for r in matched]
            return

        if "WHERE status = 'processing'" in norm:
            limit = int(params[0])
            matched = [
                r for r in sorted(self.db.sources, key=lambda x: x["id"])
                if r["status"] == "processing"
            ][:limit]
            cols = ["id", "title", "url_or_path", "source_type", "language", "status", "added_at", "content_hash"]
            self._rows = [self._format_row(r, cols) for r in matched]
            return

        if "FROM sources ORDER BY id ASC" in norm:
            cols = ["id", "title", "url_or_path", "source_type", "language", "status", "added_at"]
            self._rows = [self._format_row(r, cols) for r in sorted(self.db.sources, key=lambda x: x["id"])]
            return

        raise NotImplementedError(f"Unhandled SQL in fake relational DB: {norm}")

    def executemany(self, sql: str, params_seq, *, returning: bool = False) -> None:
        norm = " ".join(sql.split())
        self._result_sets = []
        self._rs_idx = 0

        if norm.startswith("INSERT INTO public.source_chunks"):
            for params in params_seq:
                (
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
                ) = params
                if not any(s["id"] == source_id for s in self.db.sources):
                    raise psycopg.IntegrityError("violates foreign key constraint on sources")
                existing = next(
                    (
                        c
                        for c in self.db.source_chunks
                        if c["source_id"] == source_id and c["chunk_index"] == chunk_index
                    ),
                    None,
                )
                if existing is not None:
                    existing.update(
                        {
                            "section_title": section_title,
                            "chunk_text": chunk_text,
                            "word_count": word_count,
                            "character_count": character_count,
                            "start_offset": start_offset,
                            "end_offset": end_offset,
                            "is_code": is_code,
                        }
                    )
                    self._result_sets.append([(existing["id"], chunk_index, False)])
                else:
                    self.db.next_chunk_id += 1
                    row = {
                        "id": self.db.next_chunk_id,
                        "source_id": source_id,
                        "chunk_index": chunk_index,
                        "section_title": section_title,
                        "chunk_text": chunk_text,
                        "word_count": word_count,
                        "character_count": character_count,
                        "start_offset": start_offset,
                        "end_offset": end_offset,
                        "is_code": is_code,
                        "created_at": created_at or "2026-12-08T00:00:00+00:00",
                    }
                    self.db.source_chunks.append(row)
                    self._result_sets.append([(row["id"], chunk_index, True)])
            self._rows = self._result_sets[0] if self._result_sets else []
            return

        if norm.startswith("INSERT INTO public.source_summaries"):
            for params in params_seq:
                (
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
                ) = params
                if self.db.fail_on_summary_chunk_id == chunk_id:
                    raise psycopg.OperationalError("simulated DB failure during summary write")
                chunk_row = next((c for c in self.db.source_chunks if c["id"] == chunk_id), None)
                if chunk_row is None or chunk_row["source_id"] != source_id:
                    raise psycopg.IntegrityError("violates foreign key constraint on source_chunks")

                concepts_val = getattr(key_concepts, "obj", key_concepts)
                terms_val = getattr(important_terms, "obj", important_terms)
                existing = next((s for s in self.db.source_summaries if s["chunk_id"] == chunk_id), None)
                if existing is not None:
                    existing.update(
                        {
                            "source_id": source_id,
                            "summary": summary,
                            "key_concepts": concepts_val,
                            "important_terms": terms_val,
                            "output_language": output_language,
                            "llm_provider": llm_provider,
                            "llm_model": llm_model,
                            "summary_status": summary_status,
                        }
                    )
                    self._result_sets.append([(existing["id"], False)])
                else:
                    self.db.next_summary_id += 1
                    row = {
                        "id": self.db.next_summary_id,
                        "source_id": source_id,
                        "chunk_id": chunk_id,
                        "summary": summary,
                        "key_concepts": concepts_val,
                        "important_terms": terms_val,
                        "output_language": output_language,
                        "llm_provider": llm_provider,
                        "llm_model": llm_model,
                        "summary_status": summary_status,
                        "created_at": created_at or "2026-12-08T00:00:00+00:00",
                    }
                    self.db.source_summaries.append(row)
                    self._result_sets.append([(row["id"], True)])
            self._rows = self._result_sets[0] if self._result_sets else []
            return

        raise NotImplementedError(f"Unhandled executemany SQL: {norm}")

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def nextset(self) -> bool:
        self._rs_idx += 1
        if self._rs_idx < len(self._result_sets):
            self._rows = self._result_sets[self._rs_idx]
            return True
        self._rows = []
        return False


class _RelationalFakeDB:
    def __init__(self, sources: list[dict] | None = None) -> None:
        self.sources: list[dict] = [dict(r) for r in (sources or [])]
        self.source_chunks: list[dict] = []
        self.source_summaries: list[dict] = []
        self.schema_migrations: dict[str, dict] = {}
        self.next_chunk_id = 0
        self.next_summary_id = 0
        self.rollbacks = 0
        self.fail_on_summary_chunk_id: int | None = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def transaction(self):
        return _TransactionCtx(self)

    def cursor(self, row_factory=None):
        return _RelationalFakeCursor(self, row_factory=row_factory)

    def commit(self) -> None:
        pass


def _write_artifacts(
    chk_dir: Path,
    sum_dir: Path,
    source_id: int,
    num_chunks: int = 2,
    *,
    summary_status: str = "success",
    drop_last_summary: bool = False,
    duplicate_chunk_index: bool = False,
    duplicate_summary_index: bool = False,
    summary_prefix: str = "Summary",
) -> None:
    chk_dir.mkdir(parents=True, exist_ok=True)
    sum_dir.mkdir(parents=True, exist_ok=True)

    chunks = [
        {
            "source_id": source_id,
            "chunk_index": 0 if duplicate_chunk_index else i,
            "chunk_text": f"Educational chunk {i} text for source {source_id}.",
            "section_title": f"Section {i}",
            "word_count": 7,
            "character_count": 42,
            "start_offset": i * 50,
            "end_offset": i * 50 + 42,
            "is_code": False,
            "created_at": "2026-12-08T00:00:00+00:00",
        }
        for i in range(num_chunks)
    ]
    (chk_dir / f"source_{source_id}.chunks.json").write_text(
        json.dumps({"source": {"source_id": source_id}, "chunk_count": num_chunks, "chunks": chunks}),
        encoding="utf-8",
    )

    summary_count = num_chunks - 1 if drop_last_summary else num_chunks
    summaries = [
        {
            "source_id": source_id,
            "chunk_index": 0 if duplicate_summary_index else i,
            "section_title": f"Section {i}",
            "summary": f"{summary_prefix} for chunk {i} of source {source_id}.",
            "key_concepts": [f"concept_{i}"],
            "important_terms": [f"term_{i}"],
            "language": "English",
            "status": "success",
            "provider": "ollama",
            "model": "llama3.2",
            "created_at": "2026-12-08T00:00:00+00:00",
            "error_message": None,
        }
        for i in range(summary_count)
    ]
    (sum_dir / f"source_{source_id}.summaries.json").write_text(
        json.dumps(
            {
                "source": {"source_id": source_id},
                "llm": {"provider": "ollama", "model": "llama3.2"},
                "total_chunks": num_chunks,
                "succeeded_chunks": len(summaries),
                "failed_chunks": num_chunks - len(summaries),
                "summary_status": summary_status,
                "summaries": summaries,
            }
        ),
        encoding="utf-8",
    )


class ContentStoreTests(unittest.TestCase):
    # Chunk insertion, summary insertion, FK relationships, status -> processed, idempotency
    def test_insert_chunks_summaries_fk_and_idempotent_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chk_dir = Path(tmp) / "chunks"
            sum_dir = Path(tmp) / "summaries"
            _write_artifacts(chk_dir, sum_dir, source_id=1, num_chunks=2)

            db = _RelationalFakeDB(
                [{"id": 1, "title": "Python Docs", "url_or_path": "u", "source_type": "link", "status": "processing", "processed_at": None}]
            )

            first = content_store.store_source(
                db,  # type: ignore[arg-type]
                db.sources[0],
                chunks_dir=chk_dir,
                summaries_dir=sum_dir,
            )
            self.assertEqual(first.store_status, "success")
            self.assertEqual((first.chunks_inserted, first.chunks_updated), (2, 0))
            self.assertEqual((first.summaries_inserted, first.summaries_updated), (2, 0))
            self.assertEqual(db.sources[0]["status"], "processed")
            self.assertIsNotNone(db.sources[0]["processed_at"])
            self.assertEqual(len(db.source_chunks), 2)
            self.assertEqual(len(db.source_summaries), 2)
            for chunk_row, sum_row in zip(db.source_chunks, db.source_summaries):
                self.assertEqual(sum_row["chunk_id"], chunk_row["id"])
                self.assertEqual(sum_row["source_id"], 1)

            # Second run is idempotent and skips
            second = content_store.store_source(
                db,  # type: ignore[arg-type]
                db.sources[0],
                chunks_dir=chk_dir,
                summaries_dir=sum_dir,
            )
            self.assertTrue(second.skipped)
            self.assertEqual(second.store_status, "skipped")
            self.assertEqual(len(db.source_chunks), 2)
            self.assertEqual(len(db.source_summaries), 2)

    # Upsert behavior on forced regeneration
    def test_force_store_upserts_without_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chk_dir = Path(tmp) / "chunks"
            sum_dir = Path(tmp) / "summaries"
            _write_artifacts(chk_dir, sum_dir, source_id=1, num_chunks=2, summary_prefix="V1")

            db = _RelationalFakeDB(
                [{"id": 1, "title": "Python Docs", "url_or_path": "u", "source_type": "link", "status": "processing", "processed_at": None}]
            )
            content_store.store_source(db, db.sources[0], chunks_dir=chk_dir, summaries_dir=sum_dir)  # type: ignore[arg-type]

            _write_artifacts(chk_dir, sum_dir, source_id=1, num_chunks=2, summary_prefix="V2")
            forced = content_store.store_source(
                db,  # type: ignore[arg-type]
                db.sources[0],
                chunks_dir=chk_dir,
                summaries_dir=sum_dir,
                force_store=True,
            )

            self.assertEqual(forced.store_status, "success")
            self.assertEqual((forced.chunks_inserted, forced.chunks_updated), (0, 2))
            self.assertEqual((forced.summaries_inserted, forced.summaries_updated), (0, 2))
            self.assertEqual(len(db.source_chunks), 2)
            self.assertEqual(len(db.source_summaries), 2)
            self.assertTrue(db.source_summaries[0]["summary"].startswith("V2"))

    # Transaction rollback on mid-write failure leaves zero partial chunks/summaries
    def test_transaction_rolls_back_on_summary_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chk_dir = Path(tmp) / "chunks"
            sum_dir = Path(tmp) / "summaries"
            _write_artifacts(chk_dir, sum_dir, source_id=1, num_chunks=2)

            db = _RelationalFakeDB(
                [{"id": 1, "title": "Python Docs", "url_or_path": "u", "source_type": "link", "status": "processing", "processed_at": None}]
            )
            db.fail_on_summary_chunk_id = 2  # fails on second chunk summary

            res = content_store.store_source(
                db,  # type: ignore[arg-type]
                db.sources[0],
                chunks_dir=chk_dir,
                summaries_dir=sum_dir,
            )

            self.assertEqual(res.store_status, "failed")
            self.assertEqual(db.rollbacks, 1)
            self.assertEqual(db.source_chunks, [])
            self.assertEqual(db.source_summaries, [])
            self.assertEqual(db.sources[0]["status"], "failed")
            self.assertIsNone(db.sources[0]["processed_at"])

    # Missing source, missing chunk JSON, missing summary JSON, duplicate JSON entries, partial summaries
    def test_validation_and_missing_artifact_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chk_dir = Path(tmp) / "chunks"
            sum_dir = Path(tmp) / "summaries"
            db = _RelationalFakeDB(
                [
                    {"id": 1, "title": "No Chunks", "url_or_path": "u1", "source_type": "link", "status": "processing", "processed_at": None},
                    {"id": 2, "title": "No Summaries", "url_or_path": "u2", "source_type": "link", "status": "processing", "processed_at": None},
                    {"id": 3, "title": "Partial", "url_or_path": "u3", "source_type": "link", "status": "processing", "processed_at": None},
                    {"id": 4, "title": "Dup Chunk", "url_or_path": "u4", "source_type": "link", "status": "processing", "processed_at": None},
                    {"id": 5, "title": "Dup Summary", "url_or_path": "u5", "source_type": "link", "status": "processing", "processed_at": None},
                ]
            )

            # Missing source ID 99
            missing_src = content_store.store_source(
                db,  # type: ignore[arg-type]
                {"id": 99, "title": "Ghost"},
                chunks_dir=chk_dir,
                summaries_dir=sum_dir,
            )
            self.assertEqual(missing_src.store_status, "failed")
            self.assertIn("does not exist", (missing_src.error_message or "").lower())

            # Missing chunk JSON (id=1)
            res1 = content_store.store_source(db, db.sources[0], chunks_dir=chk_dir, summaries_dir=sum_dir)  # type: ignore[arg-type]
            self.assertEqual(res1.store_status, "failed")
            self.assertEqual(db.sources[0]["status"], "failed")

            # Missing summary JSON (id=2)
            _write_artifacts(chk_dir, sum_dir, source_id=2, num_chunks=1)
            (sum_dir / "source_2.summaries.json").unlink()
            res2 = content_store.store_source(db, db.sources[1], chunks_dir=chk_dir, summaries_dir=sum_dir)  # type: ignore[arg-type]
            self.assertEqual(res2.store_status, "failed")
            self.assertEqual(db.sources[1]["status"], "failed")

            # Partial summary failure (id=3)
            _write_artifacts(chk_dir, sum_dir, source_id=3, num_chunks=2, summary_status="partial_failure", drop_last_summary=True)
            res3 = content_store.store_source(db, db.sources[2], chunks_dir=chk_dir, summaries_dir=sum_dir)  # type: ignore[arg-type]
            self.assertEqual(res3.store_status, "failed")
            self.assertEqual(db.sources[2]["status"], "failed")

            # Duplicate chunk_index in JSON (id=4)
            _write_artifacts(chk_dir, sum_dir, source_id=4, num_chunks=2, duplicate_chunk_index=True)
            res4 = content_store.store_source(db, db.sources[3], chunks_dir=chk_dir, summaries_dir=sum_dir)  # type: ignore[arg-type]
            self.assertEqual(res4.store_status, "failed")
            self.assertIn("duplicate", (res4.error_message or "").lower())

            # Duplicate summary chunk_index in JSON (id=5)
            _write_artifacts(chk_dir, sum_dir, source_id=5, num_chunks=2, duplicate_summary_index=True)
            res5 = content_store.store_source(db, db.sources[4], chunks_dir=chk_dir, summaries_dir=sum_dir)  # type: ignore[arg-type]
            self.assertEqual(res5.store_status, "failed")
            self.assertIn("duplicate", (res5.error_message or "").lower())

    # Reproducible migration runner tracks version & prevents duplicate application
    def test_migration_runner_applies_once_and_checks_checksum(self) -> None:
        db = _RelationalFakeDB()
        first = migrations.apply_migrations(db)  # type: ignore[arg-type]
        second = migrations.apply_migrations(db)  # type: ignore[arg-type]
        self.assertEqual(first, ["001_create_chunks_and_summaries.sql"])
        self.assertEqual(second, [])

        with tempfile.TemporaryDirectory() as tmp:
            mig = Path(tmp) / "001_create_chunks_and_summaries.sql"
            mig.write_text("-- tampered SQL", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                migrations.apply_migrations(db, migrations_dir=Path(tmp))  # type: ignore[arg-type]

    # End-to-end 5-stage pipeline: FETCH -> EXTRACT -> CHUNK -> SUMMARIZE -> STORE
    def test_full_five_stage_pipeline_and_store_cli_stage(self) -> None:
        html = (
            "<html><head><title>Python Sets</title></head><body><main>"
            "<h1>Python Sets</h1>"
            "<p>Sets in Python store unique unordered items and support set operations like union.</p>"
            "</main></body></html>"
        ).encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            ext_dir = Path(tmp) / "extracted"
            chk_dir = Path(tmp) / "chunks"
            sum_dir = Path(tmp) / "summaries"

            db = _RelationalFakeDB(
                [
                    {
                        "id": 1,
                        "title": "Python Sets",
                        "url_or_path": "https://docs.python.org/3/sets",
                        "source_type": "link",
                        "language": "Python",
                        "status": "pending",
                        "added_at": "2026-12-08T00:00:00+00:00",
                        "processed_at": None,
                        "error_message": None,
                        "content_hash": None,
                    }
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
                patch.object(summarizer, "CHUNKS_STORAGE_DIR", chk_dir),
                patch.object(summarizer, "SUMMARIES_STORAGE_DIR", sum_dir),
                patch.object(summarizer, "create_llm_provider", return_value=_MockLLMProvider()),
                patch.object(content_store, "CHUNKS_STORAGE_DIR", chk_dir),
                patch.object(content_store, "SUMMARIES_STORAGE_DIR", sum_dir),
                patch.object(
                    run_ingestion.requests.Session,
                    "get",
                    side_effect=lambda url, **kw: _FakeHttpResponse(html),
                ),
            ):
                first = run_ingestion.run_ingestion_batch(stage="all")
                self.assertEqual(first["succeeded"], 1)
                self.assertEqual(first["extract_succeeded"], 1)
                self.assertEqual(first["chunk_succeeded"], 1)
                self.assertEqual(first["summarize_succeeded"], 1)
                self.assertEqual(first["store_succeeded"], 1)
                self.assertEqual(db.sources[0]["status"], "processed")
                self.assertEqual(len(db.source_chunks), 1)
                self.assertEqual(len(db.source_summaries), 1)

                # Re-running store stage skips already processed source without duplicates
                rerun = run_ingestion.run_ingestion_batch(stage="store", source_id=1)
                self.assertEqual(rerun["store_skipped"], 1)
                self.assertEqual(rerun["store_attempted"], 0)
                self.assertEqual(len(db.source_chunks), 1)
                self.assertEqual(len(db.source_summaries), 1)

                # Forced store re-upserts existing rows without duplicates
                forced = run_ingestion.run_ingestion_batch(stage="store", source_id=1, force_store=True)
                self.assertEqual(forced["store_succeeded"], 1)
                self.assertEqual(len(db.source_chunks), 1)
                self.assertEqual(len(db.source_summaries), 1)


if __name__ == "__main__":
    unittest.main()
