"""Local Ollama HTTP adapter implementing BaseLLMProvider."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import requests

from llm.base import (
    BaseLLMProvider,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from llm.config import LLMConfig

logger = logging.getLogger(__name__)

RETRYABLE_HTTP_STATUSES = {429, 500, 502, 503, 504}


class OllamaProvider(BaseLLMProvider):
    """Local Ollama REST API adapter (/api/generate and /api/tags)."""

    def __init__(
        self,
        config: LLMConfig,
        *,
        session: requests.Session | None = None,
    ) -> None:
        self.config = config
        self.provider_name = "ollama"
        self.model_name = config.model
        self._owns_session = session is None
        self._session = session or requests.Session()

    def close(self) -> None:
        """Close the underlying HTTP session if owned by this provider."""
        if self._owns_session:
            self._session.close()

    def __enter__(self) -> "OllamaProvider":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def health_check(self) -> bool:
        """Check if the Ollama server is reachable and responds on /api/tags."""
        url = f"{self.config.base_url}/api/tags"
        try:
            resp = self._session.get(url, timeout=min(self.config.timeout_seconds, 5.0))
            return resp.status_code == 200
        except requests.RequestException:
            return False

    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        format_json: bool = False,
    ) -> str:
        """Call Ollama /api/generate with bounded retries, timeout, and error mapping."""
        if not prompt or not prompt.strip():
            raise ValueError("Prompt must be non-empty.")

        url = f"{self.config.base_url}/api/generate"
        payload: dict[str, Any] = {
            "model": self.config.model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": self.config.temperature,
            },
        }
        if system_prompt:
            payload["system"] = system_prompt
        if format_json:
            payload["format"] = "json"

        max_attempts = self.config.max_retries + 1
        last_error: Exception | None = None

        for attempt in range(max_attempts):
            try:
                resp = self._session.post(
                    url,
                    json=payload,
                    timeout=self.config.timeout_seconds,
                )
            except requests.Timeout as exc:
                last_error = exc
                if attempt < self.config.max_retries:
                    delay = self.config.retry_backoff_seconds * (2**attempt)
                    logger.warning(
                        "Ollama request timed out (attempt %d/%d); retrying in %.1fs",
                        attempt + 1,
                        max_attempts,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                raise LLMTimeoutError(
                    f"Ollama timed out after {self.config.timeout_seconds}s "
                    f"(attempts={max_attempts})."
                ) from exc
            except requests.ConnectionError as exc:
                last_error = exc
                if attempt < self.config.max_retries:
                    delay = self.config.retry_backoff_seconds * (2**attempt)
                    logger.warning(
                        "Ollama connection error (attempt %d/%d); retrying in %.1fs",
                        attempt + 1,
                        max_attempts,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                raise LLMUnavailableError(
                    f"Local Ollama runtime is unavailable at {self.config.base_url}."
                ) from exc
            except requests.RequestException as exc:
                raise LLMUnavailableError(f"Ollama request failed: {exc}") from exc

            status = resp.status_code
            if status == 404:
                raise LLMUnavailableError(
                    f"Ollama model '{self.config.model}' or endpoint not found (HTTP 404)."
                )
            if status in RETRYABLE_HTTP_STATUSES:
                last_error = LLMResponseError(f"Ollama returned HTTP {status}.")
                if attempt < self.config.max_retries:
                    delay = self.config.retry_backoff_seconds * (2**attempt)
                    logger.warning(
                        "Ollama returned HTTP %d (attempt %d/%d); retrying in %.1fs",
                        status,
                        attempt + 1,
                        max_attempts,
                        delay,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                raise LLMResponseError(f"Ollama returned HTTP {status} after {max_attempts} attempts.")
            if not (200 <= status < 300):
                raise LLMResponseError(f"Ollama returned unexpected HTTP status {status}.")

            try:
                body = resp.json()
            except (ValueError, json.JSONDecodeError) as exc:
                raise LLMResponseError(f"Ollama returned invalid JSON response: {exc}") from exc

            if not isinstance(body, dict):
                raise LLMResponseError("Ollama response payload must be a JSON object.")

            if body.get("error"):
                raise LLMResponseError(f"Ollama error: {body['error']}")

            text = body.get("response")
            if not isinstance(text, str) or not text.strip():
                raise LLMResponseError("Ollama returned an empty response.")

            return text.strip()

        raise LLMUnavailableError(f"Ollama generation failed: {last_error}")


def create_llm_provider(
    config: LLMConfig | None = None,
    *,
    session: requests.Session | None = None,
    client: Any | None = None,
) -> BaseLLMProvider:
    """Instantiate the configured LLM provider (re-exported for backwards compatibility)."""
    from llm.factory import create_llm_provider as _factory_create

    return _factory_create(config, session=session, client=client)
