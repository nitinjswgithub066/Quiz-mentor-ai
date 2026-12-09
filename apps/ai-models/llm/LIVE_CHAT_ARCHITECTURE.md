# QuizMentor AI — Update 2.0 Live AI Chat Architecture

## 1. End-to-End Request Flow

```text
Next.js Frontend (apps/web)
   │  HTTPS + Student Session / Auth Token
   ▼
Node.js Backend (apps/api)
   │  1. Authenticates student & checks session ownership
   │  2. Validates question payload, length, rate limits
   │  3. Streams or proxies request to Python AI Service
   ▼
Python AI Agent + LLM Service (apps/ai-models)
   │  1. Retrieves top-K relevant chunks & summaries from Neon (Milestone 7 RAG)
   │  2. Loads recent conversation history for thread_id
   │  3. Builds context-grounded prompt (`llm/prompts.py` -> `llm/chat.py`)
   │  4. Calls `GeminiProvider` (`gemini-3.8-flash` + fallback Flash models)
   │  5. Validates non-empty educational output (`LLMResponseError` on empty/blocked)
   ▼
Node.js Backend ─► Next.js Frontend (SSE / streaming text deltas + source citations)
```

## 2. Grounding & RAG Requirements

- **Bounded Context Only**: Never send the entire `source_chunks` or `sources` table to Gemini. Pass only top-K retrieved `ChatContextChunk` items (`max_context_chunks=5` default).
- **Source Priority & Honesty**: `LIVE_CHAT_SYSTEM_PROMPT` instructs the model to prioritize retrieved QuizMentor learning material and explicitly state when the supplied sources do not contain enough information.
- **No Unverified Citations**: Answers must not invent source titles or claim unsupported facts from QuizMentor sources.
- **Separate Embedding Model (Milestone 7)**: `gemini-3.8-flash` is reserved for text generation (summarization, chat, quiz generation, answer feedback). Dense vector retrieval will evaluate and configure a dedicated embedding model separately in Milestone 7.

## 3. Streaming Support

- `BaseLLMProvider.stream_generate(...)` provides a provider-independent iterator interface.
- `GeminiProvider.stream_generate(...)` uses `client.models.generate_content_stream(...)` from `google-genai`, allowing automatic fallback to configured secondary Flash models *before* the first token delta is yielded.
- `llm.chat.stream_chat_reply(...)` yields `{"event": "delta", "text": ...}` events followed by a final `{"event": "done", "provider": ..., "model": ..., "grounded_in_sources": ..., "source_ids": [...]}` metadata event compatible with FastAPI SSE (`StreamingResponse`) and Node.js proxy streaming.

## 4. Credential Isolation & Privacy

- `GEMINI_API_KEY` stays strictly server-side inside `apps/ai-models/.env` (never returned to Node.js responses or browser bundles).
- `LLMConfig.api_key` uses `repr=False`, and `GeminiProvider` scrubs API keys from error messages before logging or raising.
- Free-tier Gemini API privacy note: Google's free-tier Gemini Developer API documentation notes submitted prompts may be used for product improvement; upgrade to a paid billing tier before sending sensitive or private student data in production.

## 5. Planned Conversation Persistence & Future Extensibility (Not Yet Migrated)

Before adding tables in a future Live Chat milestone, schema changes should be reviewed separately and introduced via `agent/database/migrations/`:
- `chat_conversations` (`id`, `user_id`, `source_id` nullable, `title`, `created_at`, `updated_at`)
- `chat_messages` (`id`, `conversation_id`, `role`, `content`, `retrieved_chunk_ids`, `llm_provider`, `llm_model`, `created_at`)

Extensible modules built on the same `BaseLLMProvider` + Neon foundation:
- Quiz generation (MCQ + descriptive) with structured JSON outputs and difficulty tags.
- Answer validation and targeted misconception explanations for wrong answers.
- Personalized tutoring driven by the authoritative `quiz-engine_reference` EMA `skill_levels` scores (kept authoritative and untouched).
