"""QuizMentor AI LLM module (Gemini primary, Ollama optional)."""

from llm.base import (
    BaseLLMProvider,
    LLMAuthenticationError,
    LLMError,
    LLMRateLimitError,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from llm.chat import (
    ChatContextChunk,
    ChatTurn,
    LiveChatResponse,
    generate_chat_reply,
    stream_chat_reply,
)
from llm.config import LLMConfig, load_llm_config
from llm.factory import create_llm_provider
from llm.gemini_provider import GeminiProvider
from llm.ollama_provider import OllamaProvider
from llm.summarizer import (
    ChunkSummaryResult,
    parse_and_validate_summary_payload,
    summarize_chunk,
)

__all__ = [
    "BaseLLMProvider",
    "ChatContextChunk",
    "ChatTurn",
    "ChunkSummaryResult",
    "GeminiProvider",
    "LLMAuthenticationError",
    "LLMConfig",
    "LLMError",
    "LLMRateLimitError",
    "LLMResponseError",
    "LLMTimeoutError",
    "LLMUnavailableError",
    "LiveChatResponse",
    "OllamaProvider",
    "create_llm_provider",
    "generate_chat_reply",
    "load_llm_config",
    "parse_and_validate_summary_payload",
    "stream_chat_reply",
    "summarize_chunk",
]
