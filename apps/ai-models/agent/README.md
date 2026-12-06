# AI Agent (`apps/ai-models/agent`)

Source registry and Milestone 2 raw HTML source fetcher backed by Neon PostgreSQL.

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
│   │   └── raw/
│   ├── tests/
│   │   ├── __init__.py
│   │   └── test_source_fetcher.py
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

# 2. Run Milestone 2 source fetcher on pending Neon sources
.venv/Scripts/python.exe -m agent.run_ingestion

# 3. Run unit tests (mocked HTTP & DB)
.venv/Scripts/python.exe -m unittest discover -s agent/tests -v
```
