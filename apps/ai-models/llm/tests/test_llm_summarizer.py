"""Tests for the QuizMentor AI llm module (mocked unit tests + optional live Ollama test)."""

from __future__ import annotations

import json
import os
import unittest

import requests

from llm.base import (
    BaseLLMProvider,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from llm.config import LLMConfig, load_llm_config
from llm.ollama_provider import OllamaProvider, create_llm_provider
from llm.summarizer import parse_and_validate_summary_payload, summarize_chunk


class _FakeHttpResponse:
    def __init__(self, status_code: int = 200, json_data=None, raw_text: str = "") -> None:
        self.status_code = status_code
        self._json_data = json_data
        self._raw_text = raw_text

    def json(self):
        if isinstance(self._json_data, Exception):
            raise self._json_data
        if self._json_data is None:
            return json.loads(self._raw_text)
        return self._json_data


class _FakeSession:
    def __init__(self, responses) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []
        self.closed = False

    def post(self, url: str, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def get(self, url: str, timeout=None):
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def close(self) -> None:
        self.closed = True


class _StubProvider(BaseLLMProvider):
    def __init__(self, output: str) -> None:
        self.provider_name = "stub"
        self.model_name = "stub-model"
        self.output = output
        self.prompts: list[str] = []

    def generate(self, prompt: str, *, system_prompt: str | None = None, format_json: bool = False) -> str:
        self.prompts.append(prompt)
        return self.output

    def health_check(self) -> bool:
        return True


class LLMSummarizerTests(unittest.TestCase):
    def _config(self, max_retries: int = 2) -> LLMConfig:
        return LLMConfig(
            provider="ollama",
            base_url="http://localhost:11434",
            model="llama3.2",
            timeout_seconds=10.0,
            max_retries=max_retries,
            retry_backoff_seconds=0.0,
            temperature=0.1,
        )

    # 1. Successful summarization & structured response validation
    def test_successful_chunk_summarization(self) -> None:
        model_json = json.dumps(
            {
                "summary": "Python lists are ordered, mutable sequences that support append and slicing.",
                "key_concepts": ["mutable sequences", "list slicing"],
                "important_terms": ["list", "append()"],
            }
        )
        session = _FakeSession([_FakeHttpResponse(200, {"response": model_json})])
        # pyrefly: ignore[bad-argument-type]
        provider = OllamaProvider(self._config(), session=session)

        result = summarize_chunk(
            {
                "source_id": 1,
                "chunk_index": 0,
                "section_title": "Lists",
                "chunk_text": "Lists in Python are ordered and mutable sequences.",
                "is_code": False,
            },
            provider=provider,
            source_title="Python Documentation",
            target_language="English",
        )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.source_id, 1)
        self.assertEqual(result.chunk_index, 0)
        self.assertEqual(result.language, "English")
        self.assertEqual(result.provider, "ollama")
        self.assertEqual(result.model, "llama3.2")
        self.assertIn("ordered, mutable sequences", result.summary)
        self.assertEqual(result.key_concepts, ["mutable sequences", "list slicing"])
        self.assertEqual(result.important_terms, ["list", "append()"])

    # Code-fenced JSON parsing
    def test_parses_fenced_json_response(self) -> None:
        raw = '```json\n{"summary": "Functions encapsulate reusable blocks of logic.", "key_concepts": ["functions"], "important_terms": ["def"]}\n```'
        parsed = parse_and_validate_summary_payload(raw)
        self.assertEqual(parsed["summary"], "Functions encapsulate reusable blocks of logic.")
        self.assertEqual(parsed["key_concepts"], ["functions"])

    # 2. Empty chunk handling
    def test_empty_chunk_rejected_without_calling_provider(self) -> None:
        provider = _StubProvider("{}")
        with self.assertRaises(LLMResponseError):
            summarize_chunk(
                {"source_id": 1, "chunk_index": 0, "chunk_text": "   \n "},
                provider=provider,
            )
        self.assertEqual(provider.prompts, [])

    # 3. Invalid model responses
    def test_invalid_model_responses_rejected(self) -> None:
        invalid_payloads = [
            _FakeHttpResponse(200, {"response": ""}),
            _FakeHttpResponse(200, {"response": "not json at all"}),
            _FakeHttpResponse(200, {"response": json.dumps({"summary": "too short", "key_concepts": ["a"], "important_terms": []})}),
            _FakeHttpResponse(200, {"response": json.dumps({"summary": "Valid summary sentence here.", "key_concepts": [], "important_terms": []})}),
            _FakeHttpResponse(200, {"error": "model failed"}),
            _FakeHttpResponse(200, ValueError("bad json")),
        ]
        for resp in invalid_payloads:
            with self.subTest(resp=resp):
                # pyrefly: ignore[bad-argument-type]
                provider = OllamaProvider(self._config(max_retries=0), session=_FakeSession([resp]))
                with self.assertRaises(LLMResponseError):
                    summarize_chunk(
                        {"source_id": 1, "chunk_index": 0, "chunk_text": "Valid educational text."},
                        provider=provider,
                    )

    # 4. Model timeout
    def test_model_timeout_retries_and_raises(self) -> None:
        session = _FakeSession([requests.Timeout("t1"), requests.Timeout("t2")])
        # pyrefly: ignore[bad-argument-type]
        provider = OllamaProvider(self._config(max_retries=1), session=session)
        with self.assertRaises(LLMTimeoutError):
            summarize_chunk(
                {"source_id": 1, "chunk_index": 0, "chunk_text": "Valid educational text."},
                provider=provider,
            )
        self.assertEqual(len(session.calls), 2)

    # 5. Model unavailable (connection refused & 404 model missing)
    def test_model_unavailable_raises(self) -> None:
        conn_session = _FakeSession([requests.ConnectionError("refused"), requests.ConnectionError("refused")])
        # pyrefly: ignore[bad-argument-type]
        provider = OllamaProvider(self._config(max_retries=1), session=conn_session)
        with self.assertRaises(LLMUnavailableError):
            summarize_chunk(
                {"source_id": 1, "chunk_index": 0, "chunk_text": "Valid educational text."},
                provider=provider,
            )
        self.assertEqual(len(conn_session.calls), 2)

        not_found_session = _FakeSession([_FakeHttpResponse(404, {"error": "model not found"})])
        # pyrefly: ignore[bad-argument-type]
        provider_404 = OllamaProvider(self._config(max_retries=2), session=not_found_session)
        with self.assertRaises(LLMUnavailableError):
            summarize_chunk(
                {"source_id": 1, "chunk_index": 0, "chunk_text": "Valid educational text."},
                provider=provider_404,
            )
        self.assertEqual(len(not_found_session.calls), 1)

    # 6. Retry behavior recovers from transient 503 / timeout
    def test_retry_recovers_after_transient_error(self) -> None:
        valid = json.dumps(
            {
                "summary": "Closures retain access to variables from an enclosing lexical scope.",
                "key_concepts": ["lexical scope"],
                "important_terms": ["closure"],
            }
        )
        session = _FakeSession(
            [
                requests.Timeout("transient timeout"),
                _FakeHttpResponse(503, {"error": "busy"}),
                _FakeHttpResponse(200, {"response": valid}),
            ]
        )
        # pyrefly: ignore[bad-argument-type]
        provider = OllamaProvider(self._config(max_retries=2), session=session)
        result = summarize_chunk(
            {"source_id": 2, "chunk_index": 1, "chunk_text": "JavaScript closures capture outer variables."},
            provider=provider,
        )
        self.assertEqual(result.status, "success")
        self.assertEqual(len(session.calls), 3)

    # 12. Language preservation & config loading
    def test_language_preservation_and_env_config(self) -> None:
        provider = _StubProvider(
            json.dumps(
                {
                    "summary": "Las listas en Python almacenan colecciones ordenadas y mutables.",
                    "key_concepts": ["listas mutables"],
                    "important_terms": ["list"],
                }
            )
        )
        result = summarize_chunk(
            {
                "source_id": 1,
                "chunk_index": 0,
                "chunk_text": "Las listas en Python son secuencias mutables.",
                "document_language": "Spanish",
            },
            provider=provider,
        )
        self.assertEqual(result.language, "Spanish")
        self.assertIn("Target Output Language: Spanish", provider.prompts[0])

        with self.assertRaises(ValueError):
            create_llm_provider(LLMConfig(provider="unknown-provider"))

        cfg = load_llm_config(model="qwen2.5:3b", timeout_seconds=30.0)
        self.assertEqual(cfg.model, "qwen2.5:3b")
        self.assertEqual(cfg.timeout_seconds, 30.0)


@unittest.skipUnless(
    os.getenv("QUIZMENTOR_RUN_OLLAMA_INTEGRATION") == "1",
    "Optional live Ollama integration test (set QUIZMENTOR_RUN_OLLAMA_INTEGRATION=1 to run).",
)
class OptionalOllamaIntegrationTests(unittest.TestCase):
    def test_live_local_ollama_summarization(self) -> None:
        cfg = load_llm_config()
        with OllamaProvider(cfg) as provider:
            if not provider.health_check():
                self.skipTest(f"Ollama server not reachable at {cfg.base_url}")
            res = summarize_chunk(
                {
                    "source_id": 1,
                    "chunk_index": 0,
                    "section_title": "Python Functions",
                    "chunk_text": "In Python, functions are defined using the def keyword and return values using return.",
                },
                provider=provider,
                source_title="Python Docs",
                target_language="English",
            )
            self.assertEqual(res.status, "success")
            self.assertTrue(len(res.summary) >= 10)


if __name__ == "__main__":
    unittest.main()
