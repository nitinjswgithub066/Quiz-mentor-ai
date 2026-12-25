"""Shared root `.env` loader for Python modules in QuizMentor."""

from __future__ import annotations

from pathlib import Path

from dotenv import load_dotenv

SHARED_PACKAGE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SHARED_PACKAGE_DIR.parents[1]


def find_repo_root(start_path: Path | None = None) -> Path:
    """Walk upward to locate the monorepo root containing `apps` and `packages`."""
    current = (start_path or Path(__file__)).resolve()
    if current.is_file():
        current = current.parent

    for candidate in (current, *current.parents):
        if (candidate / "apps").is_dir() and (candidate / "packages").is_dir():
            return candidate
    return REPO_ROOT


def get_root_env_path(start_path: Path | None = None) -> Path:
    """Return the canonical monorepo root `.env` file path."""
    return find_repo_root(start_path) / ".env"


def load_root_env(*, start_path: Path | None = None, override: bool = False) -> Path | None:
    """Load the shared monorepo root `.env` if present, returning its path."""
    env_path = get_root_env_path(start_path)
    if env_path.exists():
        load_dotenv(dotenv_path=env_path, override=override)
        return env_path
    return None
