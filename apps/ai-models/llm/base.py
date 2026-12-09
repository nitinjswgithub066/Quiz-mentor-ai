"""Provider-independent LLM interface and exceptions."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator


class LLMError(Exception):
    """Base exception for LLM communication and response errors."""


class LLMUnavailableError(LLMError):
    """Raised when the configured LLM runtime or model is unreachable or missing."""


class LLMAuthenticationError(LLMUnavailableError):
    """Raised when API authentication fails due to a missing or invalid credential."""


class LLMRateLimitError(LLMUnavailableError):
    """Raised when provider rate limits or quotas are exceeded."""


class LLMTimeoutError(LLMError):
    """Raised when an LLM request exceeds the configured timeout."""


class LLMResponseError(LLMError):
    """Raised when the LLM returns empty, malformed, or invalid structured output."""


class BaseLLMProvider(ABC):
    """Abstract interface for replaceable text-generation backends."""

    provider_name: str
    model_name: str

    @abstractmethod
    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        format_json: bool = False,
    ) -> str:
        """Send a prompt to the model backend and return the raw text response."""

    def stream_generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        format_json: bool = False,
    ) -> Iterator[str]:
        """Yield generated text chunks; defaults to yielding a single full response."""
        yield self.generate(
            prompt,
            system_prompt=system_prompt,
            format_json=format_json,
        )

    @abstractmethod
    def health_check(self) -> bool:
        """Return True if the model runtime is reachable and ready."""
