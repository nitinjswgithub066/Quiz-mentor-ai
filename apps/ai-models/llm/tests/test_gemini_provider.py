"""Mocked unit tests (+ optional live test) for GeminiProvider, multi-model fallback, and config."""

from __future__ import annotations

import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from google.genai import errors as genai_errors

from llm.base import (
    LLMAuthenticationError,
    LLMRateLimitError,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from llm.config import DEFAULT_GEMINI_FALLBACK_MODELS, LLMConfig, load_llm_config
from llm.factory import create_llm_provider
from llm.gemini_provider import GeminiProvider
from llm.summarizer import summarize_chunk


class _FakeModelsAPI:
    def __init__(self, responses=None, stream_responses=None) -> None:
        self._responses = list(responses or [])
        self._stream_responses = list(stream_responses or [])
        self.calls: list[dict] = []
        self.stream_calls: list[dict] = []
        self.health_calls: list[str] = []

    def generate_content(self, *, model: str, contents: str, config=None):
        self.calls.append({"model": model, "contents": contents, "config": config})
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def generate_content_stream(self, *, model: str, contents: str, config=None):
        self.stream_calls.append({"model": model, "contents": contents, "config": config})
        nxt = self._stream_responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return iter(nxt)

    def get(self, *, model: str):
        self.health_calls.append(model)
        return SimpleNamespace(name=model)


class _FakeGeminiClient:
    def __init__(self, responses=None, stream_responses=None) -> None:
        self.models = _FakeModelsAPI(responses=responses, stream_responses=stream_responses)
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _api_error(code: int, status: str, message: str) -> genai_errors.APIError:
    return genai_errors.APIError(
        code,
        {"error": {"code": code, "status": status, "message": message}},
    )


class GeminiProviderTests(unittest.TestCase):
    def _config(
        self,
        *,
        model: str = "gemini-3.8-flash",
        fallback_models: tuple[str, ...] = (),
        max_retries: int = 2,
        api_key: str | None = "fake-test-api-key",
    ) -> LLMConfig:
        return LLMConfig(
            provider="gemini",
            model=model,
            api_key=api_key,
            fallback_models=fallback_models,
            timeout_seconds=15.0,
            max_retries=max_retries,
            retry_backoff_seconds=0.0,
            temperature=0.1,
        )

    # 1. Successful Gemini response + model metadata
    def test_successful_gemini_summarization_and_metadata(self) -> None:
        payload = json.dumps(
            {
                "summary": "Python dictionaries map unique hashable keys to values cleanly.",
                "key_concepts": ["hash tables", "key-value mapping"],
                "important_terms": ["dict", "hashable"],
            }
        )
        client = _FakeGeminiClient([SimpleNamespace(text=payload)])
        provider = GeminiProvider(self._config(), client=client)

        result = summarize_chunk(
            {
                "source_id": 1,
                "chunk_index": 0,
                "section_title": "Dictionaries",
                "chunk_text": "Dictionaries store key-value pairs indexed by hashable keys.",
            },
            provider=provider,
            source_title="Python Documentation",
            target_language="English",
        )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.provider, "gemini")
        self.assertEqual(result.model, "gemini-3.8-flash")
        self.assertEqual(client.models.calls[0]["model"], "gemini-3.8-flash")
        self.assertEqual(client.models.calls[0]["config"].response_mime_type, "application/json")

    # 2. Invalid API key (placeholder/missing & 401/403 APIError, zero secret exposure)
    def test_invalid_or_missing_api_key_fails_fast_without_leaking_secret(self) -> None:
        secret = "AIzaSyFAKE_SECRET_DO_NOT_LEAK_999"
        for bad_key in ("", None, "YOUR_GEMINI_API_KEY"):
            cfg = self._config(api_key=bad_key)
            provider = GeminiProvider(cfg)
            with self.assertRaises(LLMAuthenticationError):
                provider.generate("Explain recursion.")

        client = _FakeGeminiClient(
            [_api_error(401, "UNAUTHENTICATED", f"API key not valid: ?key={secret}")]
        )
        provider = GeminiProvider(
            self._config(api_key=secret, fallback_models=("gemini-3.5-flash-lite",), max_retries=2),
            client=client,
        )
        with self.assertRaises(LLMAuthenticationError) as ctx:
            provider.generate("Explain recursion.")
        self.assertEqual(len(client.models.calls), 1)
        self.assertNotIn(secret, str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))
        self.assertNotIn(secret, repr(provider.config))

    # 3 & 4. Rate limit & quota exhaustion handling
    def test_rate_limit_and_quota_exhaustion_raise_when_no_fallback_left(self) -> None:
        rate_client = _FakeGeminiClient(
            [
                _api_error(429, "RESOURCE_EXHAUSTED", "Rate limit reached"),
                _api_error(429, "RESOURCE_EXHAUSTED", "Quota exceeded for free tier"),
            ]
        )
        provider = GeminiProvider(self._config(max_retries=1, fallback_models=()), client=rate_client)
        with self.assertRaises(LLMRateLimitError):
            provider.generate("Explain generators.")
        self.assertEqual(len(rate_client.models.calls), 2)

    # 5. Timeout handling
    def test_timeout_retries_and_raises_llm_timeout_error(self) -> None:
        client = _FakeGeminiClient([TimeoutError("read timed out"), TimeoutError("read timed out")])
        provider = GeminiProvider(self._config(max_retries=1, fallback_models=()), client=client)
        with self.assertRaises(LLMTimeoutError):
            provider.generate("Explain async/await.")
        self.assertEqual(len(client.models.calls), 2)

    # 6. Network failure handling
    def test_network_failure_retries_and_raises_unavailable(self) -> None:
        client = _FakeGeminiClient([ConnectionError("DNS failed"), ConnectionError("DNS failed")])
        provider = GeminiProvider(
            self._config(max_retries=1, fallback_models=("gemini-3.5-flash-lite",)),
            client=client,
        )
        with self.assertRaises(LLMUnavailableError):
            provider.generate("Explain closures.")
        self.assertEqual(len(client.models.calls), 2)

    # 7. Invalid / empty JSON response
    def test_invalid_or_empty_response_rejected(self) -> None:
        bad_json_client = _FakeGeminiClient([SimpleNamespace(text="not json")])
        provider = GeminiProvider(self._config(max_retries=0), client=bad_json_client)
        with self.assertRaises(LLMResponseError):
            summarize_chunk(
                {"source_id": 1, "chunk_index": 0, "chunk_text": "Valid educational text."},
                provider=provider,
            )

        empty_client = _FakeGeminiClient([SimpleNamespace(text="   ")])
        provider_empty = GeminiProvider(self._config(max_retries=0), client=empty_client)
        with self.assertRaises(LLMResponseError):
            provider_empty.generate("Valid prompt")

    # 8. Retry handling recovers after transient 503
    def test_retry_recovers_after_transient_server_error(self) -> None:
        client = _FakeGeminiClient(
            [
                _api_error(503, "UNAVAILABLE", "Temporary backend overload"),
                SimpleNamespace(text="Recovered response from Gemini."),
            ]
        )
        provider = GeminiProvider(self._config(max_retries=1, fallback_models=()), client=client)
        out = provider.generate("Explain Python tuples.")
        self.assertEqual(out, "Recovered response from Gemini.")
        self.assertEqual(len(client.models.calls), 2)

    # 9 & 10. Multi-model fallback automatically updates active model & metadata
    def test_multimodel_fallback_switches_when_primary_unavailable_or_quota_exhausted(self) -> None:
        payload = json.dumps(
            {
                "summary": "Fallback model summarized JavaScript promises accurately.",
                "key_concepts": ["promises"],
                "important_terms": ["async"],
            }
        )
        client = _FakeGeminiClient(
            [
                _api_error(404, "NOT_FOUND", "Model gemini-3.8-flash not available"),
                _api_error(429, "RESOURCE_EXHAUSTED", "Quota exhausted on flash-lite"),
                SimpleNamespace(text=payload),
            ]
        )
        provider = GeminiProvider(
            self._config(
                model="gemini-3.8-flash",
                fallback_models=("gemini-3.5-flash-lite", "gemini-3-flash-preview"),
                max_retries=0,
            ),
            client=client,
        )
        result = summarize_chunk(
            {"source_id": 2, "chunk_index": 0, "chunk_text": "Promises represent eventual completion values."},
            provider=provider,
        )
        self.assertEqual(result.provider, "gemini")
        self.assertEqual(result.model, "gemini-3-flash-preview")
        self.assertEqual(provider.model_name, "gemini-3-flash-preview")
        self.assertEqual(
            [c["model"] for c in client.models.calls],
            ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3-flash-preview"],
        )

    # Provider selection & env config
    def test_provider_factory_and_env_config_selection(self) -> None:
        env = {
            "LLM_PROVIDER": "gemini",
            "GEMINI_API_KEY": "test-key",
            "GEMINI_MODEL": "gemini-3.8-flash",
            "GEMINI_FALLBACK_MODELS": "gemini-3.5-flash-lite, gemini-3-flash-preview",
            "LLM_TIMEOUT_SECONDS": "120",
        }
        with patch.dict(os.environ, env, clear=False):
            cfg = load_llm_config()
        self.assertEqual(cfg.provider, "gemini")
        self.assertEqual(cfg.model, "gemini-3.8-flash")
        self.assertEqual(cfg.fallback_models, ("gemini-3.5-flash-lite", "gemini-3-flash-preview"))
        self.assertEqual(cfg.timeout_seconds, 120.0)

        gemini_provider = create_llm_provider(cfg)
        self.assertIsInstance(gemini_provider, GeminiProvider)
        self.assertEqual(gemini_provider.provider_name, "gemini")

        ollama_provider = create_llm_provider(LLMConfig(provider="ollama", model="llama3.2"))
        self.assertEqual(ollama_provider.provider_name, "ollama")
        ollama_provider.close()  # type: ignore[attr-defined]

        default_cfg = LLMConfig()
        self.assertEqual(default_cfg.provider, "gemini")
        self.assertEqual(default_cfg.model, "gemini-3.8-flash")
        self.assertEqual(default_cfg.fallback_models, DEFAULT_GEMINI_FALLBACK_MODELS)

    # Streaming fallback test
    def test_stream_generate_supports_pre_chunk_fallback(self) -> None:
        client = _FakeGeminiClient(
            stream_responses=[
                _api_error(404, "NOT_FOUND", "Primary unavailable"),
                [SimpleNamespace(text="Hello "), SimpleNamespace(text="world!")],
            ]
        )
        provider = GeminiProvider(
            self._config(fallback_models=("gemini-3.5-flash-lite",), max_retries=0),
            client=client,
        )
        chunks = list(provider.stream_generate("Say hello"))
        self.assertEqual("".join(chunks), "Hello world!")
        self.assertEqual(provider.model_name, "gemini-3.5-flash-lite")


@unittest.skipUnless(
    os.getenv("QUIZMENTOR_RUN_GEMINI_INTEGRATION") == "1",
    "Optional live Gemini API test (set QUIZMENTOR_RUN_GEMINI_INTEGRATION=1 with a valid GEMINI_API_KEY).",
)
class OptionalGeminiIntegrationTests(unittest.TestCase):
    def test_live_gemini_summarization(self) -> None:
        cfg = load_llm_config(provider="gemini")
        with GeminiProvider(cfg) as provider:
            res = summarize_chunk(
                {
                    "source_id": 1,
                    "chunk_index": 0,
                    "section_title": "Python Functions",
                    "chunk_text": "In Python, functions are defined with def and can return values with return.",
                },
                provider=provider,
                source_title="Python Docs",
                target_language="English",
            )
            self.assertEqual(res.status, "success")
            self.assertEqual(res.provider, "gemini")
            self.assertTrue(len(res.summary) >= 10)


if __name__ == "__main__":
    unittest.main()
