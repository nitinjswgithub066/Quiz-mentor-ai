# AI Agent (`apps/ai-models/agent`)

Source registry (Milestone 1), raw HTML source fetcher (Milestone 2), content extractor (Milestone 3), and text chunker (Milestone 4) backed by Neon PostgreSQL.

## Structure

```text
apps/ai-models/
├── .venv/
├── agent/
│   ├── data/
│   │   └── quizmentor_agent_sources.csv
│   ├── database/
│   │   ├── __init__.py
│   │   ├── connection.py
│   │   └── schema.sql
│   ├── storage/
│   │   ├── raw/
│   │   ├── extracted/
│   │   └── chunks/
│   ├── tests/
│   │   ├── __init__.py
│   │   ├── test_content_extractor.py
│   │   ├── test_source_fetcher.py
│   │   └── test_text_chunker.py
│   ├── content_extractor.py
│   ├── run_ingestion.py
│   ├── source_fetcher.py
│   ├── source_registry.py
│   ├── text_chunker.py
│   └── README.md
├── .env
├── .env.example
├── pyrefly.toml
└── requirements.txt
```

## Text Chunking Architecture & Defaults

[`text_chunker.py`](file:///./text_chunker.py) splits extracted text from `agent/storage/extracted/` using hierarchical boundaries:
1. Markdown headings (`#`–`######`) define section context (`section_title`).
2. Oversized sections split along paragraph boundaries.
3. Oversized paragraphs split along sentence boundaries (falling back to words only if a single sentence exceeds `max_words`).
4. Fenced code blocks (` ``` ` / `~~~`) are kept intact whenever `<= max_words`; oversized code blocks fall back to line-based splitting and set `is_code = true`.
5. Consecutive chunks within large sections retain trailing overlap words (`overlap_words`), and small final sections are preserved rather than discarded.

Default `ChunkConfig` values:
- `target_words = 800`
- `max_words = 1000`
- `min_words = 100`
- `overlap_words = 100`
- Indexing: **0-based** (`chunk_index = 0, 1, ...`)

### Chunk Storage Format

Saved atomically to `agent/storage/chunks/source_<id>.chunks.json`:
- `source`: source metadata (`source_id`, `title`, `extracted_title`, `original_url_or_path`, `source_type`, `language`, `extracted_file_path`)
- `config`: active `ChunkConfig` values and `"indexing": "0-based"`
- `chunk_count`, `total_words`, `created_at`
- `chunks`: list of chunk objects containing `source_id`, `chunk_index`, `chunk_text`, `section_title`, `word_count`, `character_count`, `start_offset`, `end_offset`, `is_code`, and `created_at`

## Running from `apps/ai-models/`

```bash
# 1. Test Neon connectivity
.venv/Scripts/python.exe -m agent.database.connection

# 2. Run full ingestion (FETCH -> EXTRACT -> CHUNK)
.venv/Scripts/python.exe -m agent.run_ingestion

# 3. Run chunking only on already-extracted sources
.venv/Scripts/python.exe -m agent.run_ingestion --stage chunk

# 4. Re-chunk a specific source ID with custom chunk sizes
.venv/Scripts/python.exe -m agent.run_ingestion --stage chunk --source-id 1 --force-chunk --target-words 800 --max-words 1000 --overlap-words 100

# 5. Run all unit tests (Milestones 2, 3, and 4)
.venv/Scripts/python.exe -m unittest discover -s agent/tests -v
```

## Known Limitations

- `start_offset` and `end_offset` index into the extracted UTF-8 text file (`source_<id>.txt`), not the raw HTML/PDF.
- Section boundaries rely on Markdown heading markers (`#`–`######`) produced by `content_extractor.py`; plain TXT files without headings use the document title as `section_title`.
- Chunks are saved to local JSON only; database storage (`source_content` / embeddings) is deferred to Milestone 6+.
