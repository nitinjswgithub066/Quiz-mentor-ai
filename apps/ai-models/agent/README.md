# AI Agent (`apps/ai-models/agent`)

Source registry, Milestone 2 raw HTML source fetcher, and Milestone 3 content extractor backed by Neon PostgreSQL.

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
│   │   └── extracted/
│   ├── tests/
│   │   ├── __init__.py
│   │   ├── test_extractor.py
│   │   └── test_source_fetcher.py
│   ├── extractor.py
│   ├── source_registry.py
│   ├── source_fetcher.py
│   ├── run_ingestion.py
│   └── README.md
├── .env
├── .env.example
├── pyrefly.toml
└── requirements.txt
```

## Running from `apps/ai-models/`

```bash
# 1. Test Neon connectivity
.venv/Scripts/python.exe -m agent.database.connection

# 2. Run full ingestion (fetch pending + extract fetched sources)
.venv/Scripts/python.exe -m agent.run_ingestion

# 3. Process already-fetched sources without re-downloading
.venv/Scripts/python.exe -m agent.run_ingestion --stage extract

# 4. Extract a specific already-fetched source ID
.venv/Scripts/python.exe -m agent.run_ingestion --stage extract --source-id 1 --force-extract

# 5. Run all unit tests
.venv/Scripts/python.exe -m unittest discover -s agent/tests -v
```
