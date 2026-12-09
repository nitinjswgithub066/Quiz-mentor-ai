"""Unit tests for Update 2.0 grounded Live AI Chat (non-streaming and streaming)."""

from __future__ import annotations

import unittest

from llm.base import BaseLLMProvider, LLMResponseError
from llm.chat import ChatContextChunk, ChatTurn, generate_chat_reply, stream_chat_reply


class _StubChatProvider(BaseLLMProvider):
    def __init__(self, chunks: list[str]) -> None:
        self.provider_name = "gemini"
        self.model_name = "gemini-3.8-flash"
        self._chunks = chunks
        self.last_prompt = ""
        self.last_system_prompt = ""

    def generate(self, prompt: str, *, system_prompt: str | None = None, format_json: bool = False) -> str:
        self.last_prompt = prompt
        self.last_system_prompt = system_prompt or ""
        return "".join(self._chunks)

    def stream_generate(self, prompt: str, *, system_prompt: str | None = None, format_json: bool = False):
        self.last_prompt = prompt
        self.last_system_prompt = system_prompt or ""
        for part in self._chunks:
            yield part

    def health_check(self) -> bool:
        return True


class LiveChatTests(unittest.TestCase):
    def test_grounded_chat_includes_context_history_and_simplify_flag(self) -> None:
        provider = _StubChatProvider(
            ["A closure remembers variables from its enclosing scope even after the outer function returns."]
        )
        res = generate_chat_reply(
            "Can you simplify that with a tiny example?",
            contexts=[
                ChatContextChunk(
                    source_id=2,
                    title="JavaScript Guide (MDN)",
                    section_title="Closures",
                    chunk_index=3,
                    text="A closure is the combination of a function bundled with references to its surrounding state.",
                )
            ],
            history=[
                ChatTurn(role="user", content="What is a closure in JS?"),
                ChatTurn(role="assistant", content="It lets an inner function access outer variables."),
            ],
            simplify=True,
            provider=provider,
        )

        self.assertTrue(res.grounded_in_sources)
        self.assertEqual(res.source_ids, [2])
        self.assertEqual(res.provider, "gemini")
        self.assertEqual(res.model, "gemini-3.8-flash")
        self.assertIn("JavaScript Guide (MDN)", provider.last_prompt)
        self.assertIn("simplified language", provider.last_prompt)
        self.assertIn("User: What is a closure in JS?", provider.last_prompt)
        self.assertIn("does not contain enough information", provider.last_system_prompt)

    def test_ungrounded_question_marks_grounded_false(self) -> None:
        provider = _StubChatProvider(["The provided sources do not cover Kubernetes pods."])
        res = generate_chat_reply("How do Kubernetes pods work?", contexts=[], provider=provider)
        self.assertFalse(res.grounded_in_sources)
        self.assertEqual(res.source_ids, [])
        self.assertIn("No matching QuizMentor source chunks", provider.last_prompt)

    def test_streaming_chat_yields_deltas_then_done_metadata(self) -> None:
        provider = _StubChatProvider(["Lists ", "are mutable."])
        events = list(
            stream_chat_reply(
                "Are Python lists mutable?",
                contexts=[ChatContextChunk(source_id=1, title="Python Docs", text="Lists are mutable sequences.")],
                provider=provider,
            )
        )
        self.assertEqual(
            events,
            [
                {"event": "delta", "text": "Lists "},
                {"event": "delta", "text": "are mutable."},
                {
                    "event": "done",
                    "provider": "gemini",
                    "model": "gemini-3.8-flash",
                    "grounded_in_sources": True,
                    "source_ids": [1],
                },
            ],
        )

    def test_empty_question_and_empty_model_output_rejected(self) -> None:
        provider = _StubChatProvider(["   "])
        with self.assertRaises(ValueError):
            generate_chat_reply("   ", provider=provider)
        with self.assertRaises(LLMResponseError):
            generate_chat_reply("What is a tuple?", provider=provider)


if __name__ == "__main__":
    unittest.main()
