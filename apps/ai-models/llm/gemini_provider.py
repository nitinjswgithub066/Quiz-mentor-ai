"""Google Gemini Developer API adapter implementing BaseLLMProvider."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Iterator
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from llm.base import (
    BaseLLMProvider,
    LLMAuthenticationError,
    LLMError,
    LLMRateLimitError,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from llm.config import LLMConfig

logger = logging.getLogger(__name__)

PLACEHOLDER_API_KEYS = {
    "YOUR_GEMINI_API_KEY",
    "YOUR_API_KEY",
    "REPLACE_ME",
}
RETRYABLE_API_STATUS_CODES = {429, 500, 502, 503, 504}
AUTH_ERROR_STATUSES = {"UNAUTHENTICATED", "PERMISSION_DENIED"}
AUTH_ERROR_MARKERS = (
    "api key not valid",
    "api_key_invalid",
    "invalid api key",
    "permission denied",
    "unauthenticated",
)
QUOTA_OR_RATE_MARKERS = (
    "quota",
    "rate limit",
    "rate-limit",
    "resource_exhausted",
    "too many requests",
)
MODEL_UNAVAILABLE_MARKERS = (
    "not found",
    "not supported for generatecontent",
    "model is not available",
    "deprecated",
    "unknown model",
)
TIMEOUT_CLASS_NAMES = (
    "timeout",
    "timedout",
    "readtimeout",
    "connecttimeout",
    "writetimeout",
    "pooltimeout",
)
NETWORK_CLASS_NAMES = (
    "connecterror",
    "connectionerror",
    "networkerror",
    "requesterror",
    "remoteprotocolerror",
    "transport",
    "gaierror",
)


def _is_valid_configured_key(api_key: str | None) -> bool:
    if not isinstance(api_key, str):
        return False
    stripped = api_key.strip()
    if not stripped or stripped.upper() in PLACEHOLDER_API_KEYS:
        return False
    return True


def _sanitize_error_message(message: str, api_key: str | None = None) -> str:
    """Redact API keys or URL key query parameters from exception messages."""
    cleaned = str(message)
    if api_key and api_key.strip():
        cleaned = cleaned.replace(api_key.strip(), "[REDACTED]")
    cleaned = re.sub(r"([?&]key=)[^&\s\"']+", r"\1[REDACTED]", cleaned, flags=re.IGNORECASE)
    return cleaned


def _extract_response_text(response: Any) -> str:
    """Safely extract non-empty text from a Gemini GenerateContentResponse."""
    try:
        text = getattr(response, "text", None)
    except Exception as exc:
        raise LLMResponseError(f"Gemini response could not be read: {exc}") from exc

    if isinstance(text, str) and text.strip():
        return text.strip()

    candidates = getattr(response, "candidates", None) or []
    parts_text: list[str] = []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            part_text = getattr(part, "text", None)
            if isinstance(part_text, str) and part_text:
                parts_text.append(part_text)
    combined = "".join(parts_text).strip()
    if combined:
        return combined

    raise LLMResponseError("Gemini returned an empty response.")


def _extract_stream_chunk_text(chunk: Any) -> str:
    """Extract text delta from one streamed response chunk without raising on empty deltas."""
    try:
        text = getattr(chunk, "text", None)
        if isinstance(text, str):
            return text
    except Exception:
        return ""
    return ""


def _is_timeout_exception(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    name = type(exc).__name__.lower()
    if any(marker in name for marker in TIMEOUT_CLASS_NAMES):
        return True
    lowered = str(exc).lower()
    return "timed out" in lowered or "timeout" in lowered


def _is_network_exception(exc: Exception) -> bool:
    if isinstance(exc, (ConnectionError, OSError)):
        return True
    name = type(exc).__name__.lower()
    return any(marker in name for marker in NETWORK_CLASS_NAMES)


def _classify_api_error(
    exc: genai_errors.APIError,
    model_id: str,
    api_key: str | None,
) -> tuple[LLMError, bool, bool]:
    """Map google.genai APIError to (typed LLMError, is_retryable, allow_model_fallback)."""
    code = getattr(exc, "code", None)
    status = str(getattr(exc, "status", "") or "").upper()
    raw_msg = getattr(exc, "message", None) or str(exc)
    safe_msg = _sanitize_error_message(raw_msg, api_key)
    lowered = safe_msg.lower()

    if (
        code in {401, 403}
        or status in AUTH_ERROR_STATUSES
        or any(marker in lowered for marker in AUTH_ERROR_MARKERS)
    ):
        return (
            LLMAuthenticationError(
                f"Gemini authentication failed ({code or status or 'auth error'}): {safe_msg}"
            ),
            False,
            False,
        )

    if code == 429 or status == "RESOURCE_EXHAUSTED" or any(m in lowered for m in QUOTA_OR_RATE_MARKERS):
        return (
            LLMRateLimitError(
                f"Gemini rate limit or quota exceeded for model '{model_id}' "
                f"({code or status or 429}): {safe_msg}"
            ),
            True,
            True,
        )

    if code == 404 or status == "NOT_FOUND" or any(m in lowered for m in MODEL_UNAVAILABLE_MARKERS):
        return (
            LLMUnavailableError(
                f"Gemini model '{model_id}' is unavailable ({code or status or 404}): {safe_msg}"
            ),
            False,
            True,
        )

    if code == 504 or status == "DEADLINE_EXCEEDED":
        return (
            LLMTimeoutError(
                f"Gemini request timed out on model '{model_id}' ({code or status}): {safe_msg}"
            ),
            True,
            True,
        )

    if code in RETRYABLE_API_STATUS_CODES or status in {"UNAVAILABLE", "INTERNAL"}:
        return (
            LLMUnavailableError(
                f"Gemini service error for model '{model_id}' ({code or status}): {safe_msg}"
            ),
            True,
            True,
        )

    return (
        LLMResponseError(
            f"Gemini API rejected request for model '{model_id}' ({code or status or 'error'}): {safe_msg}"
        ),
        False,
        False,
    )


class GeminiProvider(BaseLLMProvider):
    """Google Gemini Developer API adapter using google-genai with multi-model fallback."""

    def __init__(
        self,
        config: LLMConfig,
        *,
        client: Any | None = None,
    ) -> None:
        self.config = config
        self.provider_name = "gemini"
        self.candidate_models: tuple[str, ...] = config.candidate_models
        self.model_name = config.model
        self.last_used_model: str | None = None
        self._owns_client = client is None
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not _is_valid_configured_key(self.config.api_key):
            raise LLMAuthenticationError(
                "GEMINI_API_KEY is not configured. Set a valid Gemini API key in apps/ai-models/.env."
            )
        timeout_ms = max(1, int(round(self.config.timeout_seconds * 1000)))
        self._client = genai.Client(
            api_key=self.config.api_key,
            http_options=genai_types.HttpOptions(timeout=timeout_ms),
        )
        return self._client

    def close(self) -> None:
        """Close the underlying Gemini SDK client if owned by this provider."""
        if self._owns_client and self._client is not None and hasattr(self._client, "close"):
            self._client.close()
            self._client = None

    def __enter__(self) -> "GeminiProvider":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def health_check(self) -> bool:
        """Verify Gemini API key configuration and connectivity without exposing secrets."""
        try:
            client = self._get_client()
            client.models.get(model=self.model_name)
            return True
        except Exception:
            return False

    def _build_generate_config(
        self,
        *,
        system_prompt: str | None,
        format_json: bool,
    ) -> genai_types.GenerateContentConfig:
        kwargs: dict[str, Any] = {
            "temperature": self.config.temperature,
        }
        if system_prompt:
            kwargs["system_instruction"] = system_prompt
        if format_json:
            kwargs["response_mime_type"] = "application/json"
        return genai_types.GenerateContentConfig(**kwargs)

    def _classify_exception(self, exc: Exception, model_id: str) -> tuple[LLMError, bool, bool, bool]:
        """Classify arbitrary exception into (LLMError, retryable, allow_fallback, is_network)."""
        if isinstance(exc, LLMError):
            # Already classified (e.g. empty response or authentication error).
            allow_fallback = isinstance(exc, (LLMUnavailableError, LLMTimeoutError)) and not isinstance(
                exc, LLMAuthenticationError
            )
            return exc, False, allow_fallback, False

        if isinstance(exc, genai_errors.APIError):
            mapped, retryable, allow_fallback = _classify_api_error(exc, model_id, self.config.api_key)
            return mapped, retryable, allow_fallback, False

        safe_msg = _sanitize_error_message(str(exc), self.config.api_key)
        if _is_timeout_exception(exc):
            return (
                LLMTimeoutError(
                    f"Gemini request timed out after {self.config.timeout_seconds}s on '{model_id}': {safe_msg}"
                ),
                True,
                True,
                False,
            )

        if _is_network_exception(exc):
            return (
                LLMUnavailableError(f"Gemini network request failed: {safe_msg}"),
                True,
                False,
                True,
            )

        return (
            LLMUnavailableError(f"Gemini request failed for '{model_id}': {safe_msg}"),
            False,
            False,
            False,
        )

    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        format_json: bool = False,
    ) -> str:
        """Generate text with retries and automatic fallback across configured Gemini models."""
        if not prompt or not prompt.strip():
            raise ValueError("Prompt must be non-empty.")

        client = self._get_client()
        gen_config = self._build_generate_config(system_prompt=system_prompt, format_json=format_json)
        max_attempts = self.config.max_retries + 1
        last_error: LLMError | None = None

        for model_idx, model_id in enumerate(self.candidate_models):
            has_next_model = model_idx < len(self.candidate_models) - 1

            for attempt in range(max_attempts):
                try:
                    response = client.models.generate_content(
                        model=model_id,
                        contents=prompt,
                        config=gen_config,
                    )
                    text = _extract_response_text(response)
                    self.model_name = model_id
                    self.last_used_model = model_id
                    return text
                except Exception as exc:
                    mapped_err, retryable, allow_fallback, _is_network = self._classify_exception(
                        exc, model_id
                    )
                    last_error = mapped_err

                    if isinstance(mapped_err, LLMAuthenticationError):
                        raise mapped_err from exc

                    if retryable and attempt < self.config.max_retries:
                        delay = self.config.retry_backoff_seconds * (2**attempt)
                        logger.warning(
                            "Gemini call failed on model '%s' (attempt %d/%d): %s; retrying in %.1fs",
                            model_id,
                            attempt + 1,
                            max_attempts,
                            mapped_err,
                            delay,
                        )
                        if delay > 0:
                            time.sleep(delay)
                        continue

                    if allow_fallback and has_next_model:
                        next_model = self.candidate_models[model_idx + 1]
                        logger.warning(
                            "Gemini model '%s' failed (%s); automatically switching to fallback model '%s'.",
                            model_id,
                            mapped_err,
                            next_model,
                        )
                        break

                    raise mapped_err from exc

        raise last_error or LLMUnavailableError("Gemini generation failed across all configured models.")

    def stream_generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        format_json: bool = False,
    ) -> Iterator[str]:
        """Stream generated text deltas for Update 2.0 live chat with pre-chunk fallback."""
        if not prompt or not prompt.strip():
            raise ValueError("Prompt must be non-empty.")

        client = self._get_client()
        gen_config = self._build_generate_config(system_prompt=system_prompt, format_json=format_json)
        max_attempts = self.config.max_retries + 1
        last_error: LLMError | None = None

        for model_idx, model_id in enumerate(self.candidate_models):
            has_next_model = model_idx < len(self.candidate_models) - 1

            for attempt in range(max_attempts):
                emitted_any = False
                try:
                    stream = client.models.generate_content_stream(
                        model=model_id,
                        contents=prompt,
                        config=gen_config,
                    )
                    for chunk in stream:
                        delta = _extract_stream_chunk_text(chunk)
                        if delta:
                            emitted_any = True
                            yield delta
                    if not emitted_any:
                        raise LLMResponseError("Gemini stream returned an empty response.")
                    self.model_name = model_id
                    self.last_used_model = model_id
                    return
                except Exception as exc:
                    mapped_err, retryable, allow_fallback, _is_network = self._classify_exception(
                        exc, model_id
                    )
                    last_error = mapped_err

                    if isinstance(mapped_err, LLMAuthenticationError) or emitted_any:
                        raise mapped_err from exc

                    if retryable and attempt < self.config.max_retries:
                        delay = self.config.retry_backoff_seconds * (2**attempt)
                        logger.warning(
                            "Gemini stream failed on model '%s' (attempt %d/%d): %s; retrying in %.1fs",
                            model_id,
                            attempt + 1,
                            max_attempts,
                            mapped_err,
                            delay,
                        )
                        if delay > 0:
                            time.sleep(delay)
                        continue

                    if allow_fallback and has_next_model:
                        next_model = self.candidate_models[model_idx + 1]
                        logger.warning(
                            "Gemini streaming model '%s' failed (%s); switching to fallback model '%s'.",
                            model_id,
                            mapped_err,
                            next_model,
                        )
                        break

                    raise mapped_err from exc

        raise last_error or LLMUnavailableError("Gemini streaming failed across all configured models.")
