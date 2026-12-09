# AI Agent (`apps/ai-models/agent`)

End-to-end ingestion agent backed by Neon PostgreSQL:
1. Source Registry (Milestone 1)
2. Source Fetcher (Milestone 2)
3. Content Extractor (Milestone 3)
4. Text Chunker (Milestone 4)
5. Content Summarizer via `llm/` (Milestone 5)
6. Database Content Storage in `public.source_chunks` and `public.source_summaries` (Milestone 6)

## Structure

```text
apps/ai-models/
├── .venv/
├── agent/
│   ├── data/
│   │   └── quizmentor_agent_sources.csv
│   ├── database/
│   │   ├── migrations/
│   │   │   └── 001_create_chunks_and_summaries.sql
│   │   ├── __init__.py
│   │   ├── connection.py
│   │   ├── content_store.py
│   │   ├── migrations.py
│   │   └── schema.sql
│   ├── storage/
│   │   ├── raw/
│   │   ├── extracted/
│   │   ├── chunks/
│   │   └── summaries/
│   ├── tests/
│   │   ├── __init__.py
│   │   ├── test_content_extractor.py
│   │   ├── test_content_store.py
│   │   ├── test_source_fetcher.py
│   │   ├── test_summarizer.py
│   │   └── test_text_chunker.py
│   ├── content_extractor.py
│   ├── run_ingestion.py
│   ├── source_fetcher.py
│   ├── source_registry.py
│   ├── summarizer.py
│   ├── text_chunker.py
│   └── README.md
├── llm/
└── requirements.txt
```

## Database Tables & Migrations (Milestone 6)

Milestone 6 adds two tables in [`001_create_chunks_and_summaries.sql`](file:///./database/migrations/001_create_chunks_and_summaries.sql):
- `public.source_chunks` — stores chunked text (`chunk_index`, `section_title`, `chunk_text`, `word_count`, `character_count`, `start_offset`, `end_offset`, `is_code`), with `UNIQUE (source_id, chunk_index)` and `ON DELETE CASCADE` to `public.sources(id)`.
- `public.source_summaries` — stores chunk summaries (`summary`, `key_concepts` `JSONB`, `important_terms` `JSONB`, `output_language`, `llm_provider`, `llm_model`, `summary_status`), with `UNIQUE (chunk_id)` and composite ownership foreign key `(chunk_id, source_id) -> public.source_chunks(id, source_id)`.

Apply migrations explicitly from `apps/ai-models/` (only after reviewing SQL):

```bash
.venv/Scripts/python.exe -m agent.database.migrations
```

## Running from `apps/ai-models/`

```bash
# 1. Test Neon connectivity
.venv/Scripts/python.exe -m agent.database.connection

# 2. Local-only summarization (recommended before Neon storage; zero Neon reads/writes)
.venv/Scripts/python.exe -m agent.run_ingestion --stage summarize --source-id 1 --local-only
.venv/Scripts/python.exe -m agent.run_ingestion --stage summarize --source-id 2 --local-only

# 3. Store already-chunked & already-summarized sources in Neon (only after explicit approval)
.venv/Scripts/python.exe -m agent.run_ingestion --stage store

# 3. Re-upsert a specific source ID (even if already processed)
.venv/Scripts/python.exe -m agent.run_ingestion --stage store --source-id 1 --force-store

# 4. Run full pipeline (FETCH -> EXTRACT -> CHUNK -> SUMMARIZE -> STORE)
.venv/Scripts/python.exe -m agent.run_ingestion

# 5. Run all Agent and LLM unit tests (non-destructive mocked DB/LLM)
.venv/Scripts/python.exe -m unittest discover -s agent/tests -v
.venv/Scripts/python.exe -m unittest discover -s llm/tests -v
```

## Database Validation Queries (Read-Only)

```sql
SELECT id, title, status, processed_at, error_message
FROM public.sources
ORDER BY id;

SELECT source_id, COUNT(*) AS chunk_count
FROM public.source_chunks
GROUP BY source_id
ORDER BY source_id;

SELECT source_id, COUNT(*) AS summary_count,
       COUNT(*) FILTER (WHERE summary_status = 'success') AS succeeded
FROM public.source_summaries
GROUP BY source_id
ORDER BY source_id;
```

## Known Limitations

- Sources are marked `processed` only after both chunks and summaries are stored atomically in `public.source_chunks` and `public.source_summaries`.
- Existing `processing` sources that do not yet have `source_<id>.summaries.json` (e.g., before Gemini summarization runs) will fail `--stage store` cleanly until summaries exist.
- Vector embeddings and semantic retrieval are deferred to Milestone 7.
