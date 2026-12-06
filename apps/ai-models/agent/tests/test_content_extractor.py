"""Tests for Milestone 3 Content Extractor covering HTML, PDF, TXT, Markdown, and failures."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfWriter

# pyrefly: ignore[missing-module-attribute]
from agent import content_extractor as extractor
from agent import run_ingestion


def _build_minimal_pdf(path: Path, pages_text: list[str], title: str | None = None) -> None:
    """Create a valid PDF file containing the requested per-page text (or blank pages)."""
    objects: list[bytes] = []

    page_ids: list[int] = []
    # Reserve object 1 = Catalog, object 2 = Pages, object 3 = Font
    next_obj = 4
    page_entries: list[tuple[int, int]] = []
    for _ in pages_text:
        page_id = next_obj
        content_id = next_obj + 1
        next_obj += 2
        page_ids.append(page_id)
        page_entries.append((page_id, content_id))

    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids_str}] /Count {len(page_ids)} >>".encode("ascii"))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    for (page_id, content_id), text in zip(page_entries, pages_text):
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1") if text else b""
        page_dict = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode("ascii")
        content_dict = (
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream"
        )
        objects.append(page_dict)
        objects.append(content_dict)

    info_obj_id = None
    if title:
        info_obj_id = next_obj
        safe_title = title.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        objects.append(f"<< /Title ({safe_title}) >>".encode("latin-1"))

    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(len(buf))
        buf.extend(f"{idx} 0 obj\n".encode("ascii"))
        buf.extend(obj)
        buf.extend(b"\nendobj\n")

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    info_ref = f" /Info {info_obj_id} 0 R" if info_obj_id else ""
    buf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R{info_ref} >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    path.write_bytes(bytes(buf))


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
        if "WHERE status = 'processing'" in norm:
            # pyrefly: ignore[bad-index]
            limit = int(params[0])
            self._rows = [
                dict(r) for r in sorted(self.db.rows, key=lambda x: x["id"]) if r["status"] == "processing"
            ][:limit]
            return
        if "WHERE status = 'pending'" in norm or "WITH claimed AS" in norm:
            self._rows = []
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


class ExtractorTests(unittest.TestCase):
    # 1 & 2. HTML extraction + stripping scripts, styles, nav, footer, aside
    def test_html_extraction_strips_navigation_and_scripts(self) -> None:
        html = """<!doctype html>
        <html>
        <head>
            <title>Python Lists Guide</title>
            <style>.hidden { display: none; }</style>
            <script>console.log("secret tracker");</script>
        </head>
        <body>
            <header><nav><a href="/">Home</a> <a href="/docs">Docs</a></nav></header>
            <aside class="sidebar"><nav><a href="/ref">Sidebar Links</a></nav></aside>
            <main>
                <aside class="sidebar"><nav><a href="/ref">Sidebar Links</a></nav></aside>
                <div class="advertisement">Buy Now! Ad Banner</div>
                <h1>Understanding Python Lists</h1>
                <p>Lists are mutable ordered sequences in Python.</p>
                <p>Lists are mutable ordered sequences in Python.</p>
                <ul>
                    <li>Append items using append()</li>
                    <li>Slice items using indices</li>
                </ul>
                <pre><code>nums = [1, 2, 3]\nnums.append(4)</code></pre>
            </main>
            <footer>Copyright 2026 QuizMentor</footer>
        </body>
        </html>"""

        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            ext_dir = Path(tmp) / "extracted"
            raw_dir.mkdir()
            raw_file = raw_dir / "source_1.html"
            raw_file.write_text(html, encoding="utf-8")
            (raw_dir / "source_1.meta.json").write_text(
                json.dumps({"source_id": 1, "content_type": "text/html", "file_path": str(raw_file)}),
                encoding="utf-8",
            )

            db = _FakeDB(
                [
                    {
                        "id": 1,
                        "title": "Python Lists",
                        "url_or_path": "https://docs.python.org/3/tutorial/",
                        "source_type": "link",
                        "status": "processing",
                    }
                ]
            )
            res = extractor.extract_source(
                db.rows[0],
                conn=db,  # type: ignore[arg-type]
                raw_dir=raw_dir,
                extracted_dir=ext_dir,
            )

            self.assertEqual(res.extraction_status, "success")
            self.assertEqual(res.db_status, "processing")
            self.assertEqual(db.rows[0]["status"], "processing")
            self.assertEqual(res.extracted_title, "Python Lists Guide")
            self.assertEqual(res.detected_format, "html")

            saved_text = Path(res.extracted_file_path or "").read_text(encoding="utf-8")
            self.assertIn("# Understanding Python Lists", saved_text)
            self.assertIn("Lists are mutable ordered sequences in Python.", saved_text)
            self.assertIn("nums.append(4)", saved_text)
            self.assertEqual(saved_text.count("Lists are mutable ordered sequences in Python."), 1)
            self.assertNotIn("secret tracker", saved_text)
            self.assertNotIn("Sidebar Links", saved_text)
            self.assertNotIn("Buy Now! Ad Banner", saved_text)
            self.assertNotIn("Copyright 2026", saved_text)
            self.assertTrue(raw_file.exists())

            meta = json.loads(Path(res.meta_path or "").read_text(encoding="utf-8"))
            self.assertEqual(meta["source_id"], 1)
            self.assertEqual(meta["title"], "Python Lists")
            self.assertEqual(meta["extraction_status"], "success")
            self.assertEqual(meta["character_count"], len(saved_text))

    # 3. PDF text extraction preserving page order
    def test_pdf_extraction_preserves_page_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            ext_dir = Path(tmp) / "extracted"
            raw_dir.mkdir()
            pdf_path = raw_dir / "source_2.pdf"
            _build_minimal_pdf(
                pdf_path,
                pages_text=[
                    "Page One: Introduction to C Pointers and Memory Addresses.",
                    "Page Two: Pointer Arithmetic and Array Indexing Basics.",
                ],
                title="C Pointers Guide",
            )

            res = extractor.extract_source(
                {
                    "id": 2,
                    "title": "C Pointers",
                    "url_or_path": "c_pointers.pdf",
                    "source_type": "pdf",
                    "status": "processing",
                },
                raw_dir=raw_dir,
                extracted_dir=ext_dir,
            )

            self.assertEqual(res.extraction_status, "success")
            self.assertEqual(res.detected_format, "pdf")
            self.assertEqual(res.extracted_title, "C Pointers Guide")
            content = Path(res.extracted_file_path or "").read_text(encoding="utf-8")
            p1_idx = content.index("Page One:")
            p2_idx = content.index("Page Two:")
            self.assertLess(p1_idx, p2_idx)

    # 4. Empty or image-only PDF fails cleanly
    def test_empty_or_image_only_pdf_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            ext_dir = Path(tmp) / "extracted"
            raw_dir.mkdir()
            blank_pdf = raw_dir / "source_3.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=612, height=792)
            with blank_pdf.open("wb") as handle:
                writer.write(handle)

            db = _FakeDB(
                [
                    {
                        "id": 3,
                        "title": "Scanned Book",
                        "url_or_path": "scanned.pdf",
                        "source_type": "pdf",
                        "status": "processing",
                    }
                ]
            )
            res = extractor.extract_source(
                db.rows[0],
                conn=db,  # type: ignore[arg-type]
                raw_dir=raw_dir,
                extracted_dir=ext_dir,
            )

            self.assertEqual(res.extraction_status, "failed")
            self.assertEqual(db.rows[0]["status"], "failed")
            self.assertIn("no extractable text", (res.error_message or "").lower())
            self.assertFalse((ext_dir / "source_3.txt").exists())

    # 5. TXT extraction
    def test_txt_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            ext_dir = Path(tmp) / "extracted"
            raw_dir.mkdir()
            txt_file = raw_dir / "source_4.txt"
            txt_file.write_text(
                "\ufeffJavaScript Closures Overview\r\n\r\n\r\n"
                "A closure gives a function access to its outer lexical scope.\r\n",
                encoding="utf-8",
            )

            res = extractor.extract_source(
                {
                    "id": 4,
                    "title": "JS Closures",
                    "url_or_path": "closures.txt",
                    "source_type": "note",
                    "status": "processing",
                },
                raw_dir=raw_dir,
                extracted_dir=ext_dir,
            )

            self.assertEqual(res.extraction_status, "success")
            self.assertEqual(res.detected_format, "txt")
            saved = Path(res.extracted_file_path or "").read_text(encoding="utf-8")
            self.assertNotIn("\r", saved)
            self.assertNotIn("\n\n\n", saved)
            self.assertIn("outer lexical scope", saved)

    # 6. Markdown extraction
    def test_markdown_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            ext_dir = Path(tmp) / "extracted"
            raw_dir.mkdir()
            md_file = raw_dir / "source_5.md"
            md_file.write_text(
                "# SQL Joins Reference\n\n"
                "Use `INNER JOIN` to return matching rows from both tables.\n\n"
                "```sql\nSELECT * FROM users u INNER JOIN scores s ON u.id = s.user_id;\n```\n",
                encoding="utf-8",
            )

            res = extractor.extract_source(
                {
                    "id": 5,
                    "title": "SQL Joins",
                    "url_or_path": "joins.md",
                    "source_type": "note",
                    "status": "processing",
                },
                raw_dir=raw_dir,
                extracted_dir=ext_dir,
            )

            self.assertEqual(res.extraction_status, "success")
            self.assertEqual(res.detected_format, "md")
            self.assertEqual(res.extracted_title, "SQL Joins Reference")
            saved = Path(res.extracted_file_path or "").read_text(encoding="utf-8")
            self.assertIn("```sql", saved)

    # 7. Unsupported format
    def test_unsupported_format_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            ext_dir = Path(tmp) / "extracted"
            raw_dir.mkdir()
            docx_file = raw_dir / "slides.docx"
            docx_file.write_bytes(b"PK\x03\x04dummy")

            db = _FakeDB(
                [
                    {
                        "id": 6,
                        "title": "Slides",
                        "url_or_path": str(docx_file),
                        "raw_file_path": str(docx_file),
                        "source_type": "note",
                        "status": "processing",
                    }
                ]
            )
            res = extractor.extract_source(
                db.rows[0],
                conn=db,  # type: ignore[arg-type]
                raw_dir=raw_dir,
                extracted_dir=ext_dir,
            )

            self.assertEqual(res.extraction_status, "failed")
            self.assertEqual(db.rows[0]["status"], "failed")
            self.assertIn("unsupported", (res.error_message or "").lower())

    # 8. Missing raw file
    def test_missing_raw_file_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            ext_dir = Path(tmp) / "extracted"
            raw_dir.mkdir()
            db = _FakeDB(
                [
                    {
                        "id": 7,
                        "title": "Missing Source",
                        "url_or_path": "https://example.com/missing",
                        "source_type": "link",
                        "status": "processing",
                    }
                ]
            )
            res = extractor.extract_source(
                db.rows[0],
                conn=db,  # type: ignore[arg-type]
                raw_dir=raw_dir,
                extracted_dir=ext_dir,
            )

            self.assertEqual(res.extraction_status, "failed")
            self.assertEqual(db.rows[0]["status"], "failed")
            self.assertIn("not found", (res.error_message or "").lower())

    # 9. Empty extracted content, boilerplate-only HTML, corrupted PDF, encoding error
    def test_empty_boilerplate_and_encoding_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            ext_dir = Path(tmp) / "extracted"
            raw_dir.mkdir()

            # Nav/script-only HTML leaves empty content
            nav_only = raw_dir / "source_8.html"
            nav_only.write_text(
                "<html><body><nav>Home Docs</nav><script>var x=1;</script></body></html>",
                encoding="utf-8",
            )
            res_nav = extractor.extract_source(
                {"id": 8, "title": "Nav Only", "url_or_path": "https://example.com", "source_type": "link"},
                raw_dir=raw_dir,
                extracted_dir=ext_dir,
            )
            self.assertEqual(res_nav.extraction_status, "failed")

            # Corrupted PDF
            bad_pdf = raw_dir / "source_9.pdf"
            bad_pdf.write_bytes(b"%PDF-corrupt-bytes")
            res_pdf = extractor.extract_source(
                {"id": 9, "title": "Corrupt PDF", "url_or_path": "bad.pdf", "source_type": "pdf"},
                raw_dir=raw_dir,
                extracted_dir=ext_dir,
            )
            self.assertEqual(res_pdf.extraction_status, "failed")

            # Empty TXT file fails cleanly
            empty_txt = raw_dir / "source_11.txt"
            empty_txt.write_text("", encoding="utf-8")
            res_empty = extractor.extract_source(
                {"id": 11, "title": "Empty File", "url_or_path": "empty.txt", "source_type": "note"},
                raw_dir=raw_dir,
                extracted_dir=ext_dir,
            )
            self.assertEqual(res_empty.extraction_status, "failed")

            # Encoding error in TXT
            bad_txt = raw_dir / "source_10.txt"
            bad_txt.write_bytes(b"\xff\xfe\xfa\xfb\x80\x81")
            res_txt = extractor.extract_source(
                {"id": 10, "title": "Bad Encoding", "url_or_path": "bad.txt", "source_type": "note"},
                raw_dir=raw_dir,
                extracted_dir=ext_dir,
            )
            self.assertEqual(res_txt.extraction_status, "failed")
            self.assertIn("encoding", (res_txt.error_message or "").lower())

    # 10. Integration: process already-fetched sources via run_ingestion without re-downloading
    def test_ingestion_extracts_already_fetched_without_redownload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw"
            ext_dir = Path(tmp) / "extracted"
            raw_dir.mkdir()

            (raw_dir / "source_1.html").write_text(
                "<html><head><title>Doc 1</title></head><body><main><h1>Doc 1</h1>"
                "<p>Python functions are first-class objects in the language.</p></main></body></html>",
                encoding="utf-8",
            )

            db = _FakeDB(
                [
                    {
                        "id": 1,
                        "title": "Doc 1",
                        "url_or_path": "https://docs.python.org/3/",
                        "source_type": "link",
                        "language": "Python",
                        "status": "processing",
                        "added_at": "2026-12-03T22:59:00+05:30",
                        "content_hash": "abc123",
                    },
                    {
                        "id": 2,
                        "title": "Missing Raw",
                        "url_or_path": "https://example.com/2",
                        "source_type": "link",
                        "language": "C",
                        "status": "processing",
                        "added_at": "2026-12-03T22:59:00+05:30",
                        "content_hash": "def456",
                    },
                ]
            )

            with (
                patch.object(run_ingestion, "get_connection", return_value=db),
                patch.object(run_ingestion, "init_schema"),
                patch.object(run_ingestion, "load_env"),
                patch.object(extractor, "RAW_STORAGE_DIR", raw_dir),
                patch.object(extractor, "EXTRACTED_STORAGE_DIR", ext_dir),
                patch.object(
                    run_ingestion.requests.Session,
                    "get",
                    side_effect=AssertionError("Should not make HTTP requests during extract stage"),
                ),
            ):
                first = run_ingestion.run_ingestion_batch(stage="extract")
                second = run_ingestion.run_ingestion_batch(stage="extract")

            self.assertEqual(first["extract_attempted"], 2)
            self.assertEqual(first["extract_succeeded"], 1)
            self.assertEqual(first["extract_failed"], 1)
            self.assertEqual(db.rows[0]["status"], "processing")
            self.assertEqual(db.rows[1]["status"], "failed")
            self.assertTrue((ext_dir / "source_1.txt").exists())

            # Second run skips already-extracted source 1 and ignores failed source 2
            self.assertEqual(second["extract_attempted"], 0)
            self.assertEqual(second["extract_skipped"], 1)


if __name__ == "__main__":
    unittest.main()
