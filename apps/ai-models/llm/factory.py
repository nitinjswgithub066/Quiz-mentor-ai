"""Provider factory for replaceable LLM backends (Gemini primary, Ollama optional)."""

from __future__ import annotations

from typing import Any

import requests

from llm.base import BaseLLMProvider
from llm.config import LLMConfig, load_llm_config
from llm.gemini_provider import GeminiProvider
from llm.ollama_provider import OllamaProvider


def create_llm_provider(
    config: LLMConfig | None = None,
    *,
    session: requests.Session | None = None,
    client: Any | None = None,
) -> BaseLLMProvider:
    """Instantiate the configured LLM provider ('gemini' primary or 'ollama' optional)."""
    cfg = config or load_llm_config()
    if cfg.provider == "gemini":
        return GeminiProvider(cfg, client=client)
    if cfg.provider == "ollama":
        return OllamaProvider(cfg, session=session)
    raise ValueError(f"Unsupported LLM provider: '{cfg.provider}'.")
