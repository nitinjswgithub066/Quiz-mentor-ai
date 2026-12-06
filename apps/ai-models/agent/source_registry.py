"""CSV-backed source registry for Neon PostgreSQL."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Iterable

import psycopg
from psycopg.rows import dict_row

DEFAULT_CSV_PATH = Path(__file__).resolve().parent / "data" / "quizmentor_agent_sources.csv"
VALID_SOURCE_TYPES = {"link", "pdf", "book", "note"}
VALID_STATUSES = {"pending", "processing", "processed", "failed"}


def load_sources_from_csv(
    csv_path: Path = DEFAULT_CSV_PATH,
    only_titles: Iterable[str] | None = None,
) -> list[dict[str, str]]:
    """Read source rows from CSV and optionally filter to requested titles."""
    if not csv_path.exists():
        raise FileNotFoundError(f"Source CSV not found: {csv_path}")

    filters = [t.strip().lower() for t in only_titles] if only_titles else None
    records: list[dict[str, str]] = []

    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            title = (row.get("title") or "").strip()
            url_or_path = (row.get("url_or_path") or "").strip()
            source_type = (row.get("source_type") or "").strip().lower()
            language = (row.get("language") or "").strip() or None
            status = (row.get("status") or "pending").strip().lower()
            added_at = (row.get("added_at") or "").strip() or None

            if not title or not url_or_path:
                raise ValueError(f"CSV row missing required title/url_or_path: {row}")
            if source_type not in VALID_SOURCE_TYPES:
                raise ValueError(f"Invalid source_type '{source_type}' for '{title}'")
            if status not in VALID_STATUSES:
                raise ValueError(f"Invalid status '{status}' for '{title}'")

            if filters is not None:
                title_lower = title.lower()
                if not any(title_lower == f or title_lower.startswith(f) for f in filters):
                    continue

            records.append(
                {
                    "title": title,
                    "url_or_path": url_or_path,
                    "source_type": source_type,
                    # pyrefly: ignore[bad-assignment]
                    "language": language,
                    "status": status,
                    # pyrefly: ignore[bad-assignment]
                    "added_at": added_at,
                }
            )

    return records


def register_sources(
    conn: psycopg.Connection,
    records: Iterable[dict[str, str]],
) -> tuple[int, int]:
    """Insert source records into Neon PostgreSQL, skipping existing url_or_path rows."""
    inserted = 0
    skipped = 0

    with conn.cursor() as cur:
        for rec in records:
            cur.execute(
                "SELECT id FROM sources WHERE url_or_path = %s LIMIT 1;",
                (rec["url_or_path"],),
            )
            if cur.fetchone() is not None:
                skipped += 1
                continue

            if rec.get("added_at"):
                cur.execute(
                    """
                    INSERT INTO sources (title, url_or_path, source_type, language, status, added_at)
                    VALUES (%s, %s, %s, %s, %s, %s);
                    """,
                    (
                        rec["title"],
                        rec["url_or_path"],
                        rec["source_type"],
                        rec["language"],
                        rec["status"],
                        rec["added_at"],
                    ),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO sources (title, url_or_path, source_type, language, status)
                    VALUES (%s, %s, %s, %s, %s);
                    """,
                    (
                        rec["title"],
                        rec["url_or_path"],
                        rec["source_type"],
                        rec["language"],
                        rec["status"],
                    ),
                )
            inserted += 1

    conn.commit()
    return inserted, skipped


def list_sources(conn: psycopg.Connection) -> list[dict]:
    """Fetch all registered source rows ordered by id."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT id, title, url_or_path, source_type, language, status, added_at
            FROM sources
            ORDER BY id ASC;
            """
        )
        return list(cur.fetchall())
