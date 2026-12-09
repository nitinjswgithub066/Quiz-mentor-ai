# QuizMentor AI — LLM Module (`apps/ai-models/llm`)

Provider-independent LLM interface, chunk summarization, and Update 2.0 Live AI Chat layer.
Uses Google Gemini Developer API (`google-genai`) with `gemini-3.8-flash` as primary model and automatic fallback across configured Flash models (`gemini-3.5-flash-lite`, `gemini-3-flash-preview`, `gemini-2.5-flash`), while retaining local Ollama support as an optional legacy adapter.

## Structure

```text
apps/ai-models/llm/
├── __init__.py
├── LIVE_CHAT_ARCHITECTURE.md # Update 2.0 Live AI Chat design & RAG contract
├── base.py                   # BaseLLMProvider interface and typed LLM exceptions
├── chat.py                   # Grounded Update 2.0 student chat & streaming helper
├── config.py                 # Environment-driven LLMConfig (Gemini primary, Ollama legacy)
├── factory.py                # create_llm_provider factory
├── gemini_provider.py        # Google Gemini SDK adapter + multi-model fallback
├── ollama_provider.py        # Optional local Ollama REST adapter (/api/generate, /api/tags)
├── prompts.py                # Grounded summarization & Live Chat prompt templates
├── summarizer.py             # Chunk-level summarization + JSON schema validation
├── tests/
│   ├── __init__.py
│   ├── test_gemini_provider.py
│   ├── test_live_chat.py
│   └── test_llm_summarizer.py
└── README.md
```

## Configuration (`.env` in `apps/ai-models/`)

```ini
LLM_PROVIDER="gemini"
GEMINI_API_KEY="YOUR_GEMINI_API_KEY"
GEMINI_MODEL="gemini-3.8-flash"
GEMINI_FALLBACK_MODELS="gemini-3.5-flash-lite,gemini-3-flash-preview,gemini-2.5-flash"
LLM_TIMEOUT_SECONDS=120
LLM_MAX_RETRIES=2
LLM_RETRY_BACKOFF_SECONDS=1.0
LLM_TEMPERATURE=0.1
SUMMARIZER_LANGUAGE="English"
```

> [!NOTE]
> `gemini-3.8-flash` handles text generation (summarization, chat, quiz generation). Vector embeddings for Milestone 7 will evaluate and configure a dedicated embedding model separately.

## Running Tests from `apps/ai-models/`

```bash
.venv/Scripts/python.exe -m compileall -q llm
.venv/Scripts/python.exe -m unittest discover -s llm/tests -v
```

To run the optional live Gemini integration test (requires a valid `GEMINI_API_KEY` and explicit consent to use API quota):

```bash
QUIZMENTOR_RUN_GEMINI_INTEGRATION=1 .venv/Scripts/python.exe -m unittest llm.tests.test_gemini_provider.OptionalGeminiIntegrationTests -v
```
