"""PostgreSQL (Neon) database connection and schema initialization."""

from __future__ import annotations

import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv

AGENT_DIR = Path(__file__).resolve().parents[1]
AI_MODELS_DIR = AGENT_DIR.parent
REPO_ROOT = AI_MODELS_DIR.parents[1]
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def load_env() -> None:
    """Load environment variables from ai-models/.env (or fallback .env locations)."""
    for env_path in (
        AI_MODELS_DIR / ".env",
        AGENT_DIR / ".env",
        REPO_ROOT / ".env",
    ):
        if env_path.exists():
            load_dotenv(dotenv_path=env_path, override=False)


def get_database_url() -> str:
    """Return DATABASE_URL from environment, raising if missing or unconfigured."""
    load_env()
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url or "your_neon_connection_string" in database_url:
        raise RuntimeError(
            "DATABASE_URL is not configured. Set your Neon PostgreSQL connection "
            f"string in {AI_MODELS_DIR / '.env'}."
        )
    return database_url


def get_connection() -> psycopg.Connection:
    """Open and return a Psycopg 3 connection to Neon PostgreSQL."""
    return psycopg.connect(get_database_url())


def init_schema(conn: psycopg.Connection) -> None:
    """Execute schema.sql to create the sources table and indexes if missing."""
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with conn.cursor() as cur:
        # pyrefly: ignore[no-matching-overload]
        cur.execute(schema_sql)
    conn.commit()


def test_connection() -> None:
    """Verify connectivity to Neon PostgreSQL and print server metadata."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database(), version();")
            # pyrefly: ignore[not-iterable]
            db_name, version = cur.fetchone()
    print(f"Connected to Neon PostgreSQL database: {db_name}")
    print(f"Server version: {version}")


if __name__ == "__main__":
    test_connection()
