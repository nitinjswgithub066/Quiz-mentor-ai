"""Reproducible SQL migration runner for QuizMentor AI Neon PostgreSQL."""

from __future__ import annotations

import hashlib
import logging
import sys
from pathlib import Path

import psycopg

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agent.database.connection import get_connection

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def list_migration_files(migrations_dir: Path | None = None) -> list[Path]:
    """Return ordered *.sql migration files from migrations_dir."""
    target = migrations_dir or MIGRATIONS_DIR
    if not target.exists():
        return []
    return sorted(target.glob("*.sql"))


def _ensure_migrations_table(conn: psycopg.Connection) -> None:
    """Create public.schema_migrations tracking table if missing."""
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS public.schema_migrations (
                version TEXT PRIMARY KEY,
                checksum TEXT NOT NULL,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )


def apply_migrations(
    conn: psycopg.Connection,
    *,
    migrations_dir: Path | None = None,
) -> list[str]:
    """Apply any unapplied *.sql migrations atomically in version order."""
    files = list_migration_files(migrations_dir)
    applied_now: list[str] = []

    with conn.transaction():
        _ensure_migrations_table(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT version, checksum FROM public.schema_migrations;")
            existing = {row[0]: row[1] for row in cur.fetchall()}

            for sql_path in files:
                version = sql_path.name
                sql_text = sql_path.read_text(encoding="utf-8")
                checksum = hashlib.sha256(sql_text.encode("utf-8")).hexdigest()

                if version in existing:
                    if existing[version] != checksum:
                        raise RuntimeError(
                            f"Migration '{version}' checksum mismatch against applied database history."
                        )
                    continue

                # pyrefly: ignore[no-matching-overload]
                cur.execute(sql_text)
                cur.execute(
                    "INSERT INTO public.schema_migrations (version, checksum) VALUES (%s, %s);",
                    (version, checksum),
                )
                applied_now.append(version)

    return applied_now


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
    with get_connection() as conn:
        applied = apply_migrations(conn)
    if applied:
        logger.info("Applied migration(s): %s", ", ".join(applied))
    else:
        logger.info("All migrations are already applied.")


if __name__ == "__main__":
    main()
