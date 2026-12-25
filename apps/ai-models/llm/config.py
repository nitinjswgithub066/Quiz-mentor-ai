"""Environment-driven configuration for the QuizMentor AI LLM module."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

LLM_DIR = Path(__file__).resolve().parent
AI_MODELS_DIR = LLM_DIR.parent
REPO_ROOT = AI_MODELS_DIR.parents[1]
PACKAGES_DIR = REPO_ROOT / "packages"

if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

try:
    from shared.python.env_loader import load_root_env as _shared_load_root_env
except ImportError:
    _shared_load_root_env = None

DEFAULT_LLM_PROVIDER = "gemini"
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_GEMINI_FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
)
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "llama3.2"
DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_MAX_RETRIES = 2
DEFAULT_RETRY_BACKOFF_SECONDS = 1.0
DEFAULT_TEMPERATURE = 0.1


def _load_dotenv_files() -> None:
    """Load environment variables from the shared monorepo root `.env` without overriding."""
    if _shared_load_root_env is not None:
        _shared_load_root_env(start_path=AI_MODELS_DIR, override=False)
        return
    root_env = REPO_ROOT / ".env"
    if root_env.exists():
        load_dotenv(dotenv_path=root_env, override=False)


def _parse_float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid float value for environment variable {name}.") from exc


def _parse_int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid integer value for environment variable {name}.") from exc


def _normalize_model_list(models: str | Iterable[str] | None, *, exclude: str = "") -> tuple[str, ...]:
    """Normalize comma-separated or iterable model names into a deduplicated tuple."""
    if models is None:
        return ()
    items = models.split(",") if isinstance(models, str) else models
    cleaned: list[str] = []
    seen = {exclude.strip()} if exclude.strip() else set()
    for item in items:
        name = str(item).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        cleaned.append(name)
    return tuple(cleaned)


@dataclass(frozen=True)
class LLMConfig:
    """Provider-independent configuration for LLM summarization and live chat."""

    provider: str = DEFAULT_LLM_PROVIDER
    base_url: str = DEFAULT_OLLAMA_BASE_URL
    model: str = DEFAULT_GEMINI_MODEL
    api_key: str | None = field(default=None, repr=False)
    fallback_models: tuple[str, ...] = DEFAULT_GEMINI_FALLBACK_MODELS
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_retries: int = DEFAULT_MAX_RETRIES
    retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS
    temperature: float = DEFAULT_TEMPERATURE

    def __post_init__(self) -> None:
        provider_clean = self.provider.strip().lower()
        object.__setattr__(self, "provider", provider_clean)
        if not provider_clean:
            raise ValueError("LLM provider must be non-empty.")

        cleaned_url = self.base_url.strip().rstrip("/")
        parsed = urlparse(cleaned_url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("LLM base_url must be a valid HTTP/HTTPS URL.")
        object.__setattr__(self, "base_url", cleaned_url)

        model_clean = self.model.strip()
        if not model_clean:
            raise ValueError("LLM model name must be non-empty.")
        object.__setattr__(self, "model", model_clean)

        cleaned_key = self.api_key.strip() if isinstance(self.api_key, str) else None
        object.__setattr__(self, "api_key", cleaned_key or None)

        normalized_fallbacks = _normalize_model_list(self.fallback_models, exclude=model_clean)
        object.__setattr__(self, "fallback_models", normalized_fallbacks)

        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be > 0.")
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0.")
        if self.retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds must be >= 0.")
        if not (0.0 <= self.temperature <= 2.0):
            raise ValueError("temperature must be between 0.0 and 2.0.")

    @property
    def candidate_models(self) -> tuple[str, ...]:
        """Return ordered primary + fallback model IDs."""
        return (self.model, *self.fallback_models)


def load_llm_config(
    *,
    provider: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    fallback_models: str | Iterable[str] | None = None,
    timeout_seconds: float | None = None,
    max_retries: int | None = None,
    retry_backoff_seconds: float | None = None,
    temperature: float | None = None,
) -> LLMConfig:
    """Load LLMConfig from environment variables with optional explicit overrides."""
    _load_dotenv_files()

    resolved_provider = (provider or os.getenv("LLM_PROVIDER") or DEFAULT_LLM_PROVIDER).strip().lower()

    if resolved_provider == "ollama":
        resolved_model = model or os.getenv("OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL
        resolved_fallbacks = (
            _normalize_model_list(fallback_models, exclude=resolved_model)
            if fallback_models is not None
            else ()
        )
    else:
        resolved_model = model or os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
        env_fallbacks = os.getenv("GEMINI_FALLBACK_MODELS")
        if fallback_models is not None:
            resolved_fallbacks = _normalize_model_list(fallback_models, exclude=resolved_model)
        elif env_fallbacks is not None:
            resolved_fallbacks = _normalize_model_list(env_fallbacks, exclude=resolved_model)
        else:
            resolved_fallbacks = _normalize_model_list(
                DEFAULT_GEMINI_FALLBACK_MODELS,
                exclude=resolved_model,
            )

    resolved_api_key = api_key if api_key is not None else os.getenv("GEMINI_API_KEY")

    return LLMConfig(
        provider=resolved_provider,
        base_url=base_url or os.getenv("OLLAMA_BASE_URL") or DEFAULT_OLLAMA_BASE_URL,
        model=resolved_model,
        api_key=resolved_api_key,
        fallback_models=resolved_fallbacks,
        timeout_seconds=(
            timeout_seconds
            if timeout_seconds is not None
            else _parse_float_env("LLM_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS)
        ),
        max_retries=(
            max_retries
            if max_retries is not None
            else _parse_int_env("LLM_MAX_RETRIES", DEFAULT_MAX_RETRIES)
        ),
        retry_backoff_seconds=(
            retry_backoff_seconds
            if retry_backoff_seconds is not None
            else _parse_float_env("LLM_RETRY_BACKOFF_SECONDS", DEFAULT_RETRY_BACKOFF_SECONDS)
        ),
        temperature=(
            temperature
            if temperature is not None
            else _parse_float_env("LLM_TEMPERATURE", DEFAULT_TEMPERATURE)
        ),
    )
