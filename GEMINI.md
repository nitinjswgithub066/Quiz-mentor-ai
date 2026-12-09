# QuizMentor AI — Project Rules

## QuizMentor Production Database Safety Rule

The Neon PostgreSQL database (`neondb`, schema `public`) configured in `apps/ai-models/.env` is the **production database**, not a disposable scratch/test database. Follow these rules permanently across all milestones (Milestones 5–9 and beyond):

1. **Never modify production Neon data without explicit user approval.**
2. **Prefer local testing before production database operations.** Validate chunking, Gemini summarization, chat, and quiz generation locally against `agent/storage/` files or mocked DB connections first (`--local-only` where supported).
3. **Explain before every database write.** Before executing any database write or migration, clearly list the exact tables, operations (`CREATE`, `INSERT`, `UPDATE`, `DELETE`, `UPSERT`), and record IDs/statuses that will be affected.
4. **Read-only inspection is allowed without write approval.** `SELECT` / `EXPLAIN` / schema inspection queries (with read-only connections and no credential exposure) may run without separate write approval.
5. **Never run migrations, inserts, updates, deletes, or bulk storage operations without approval.** Specifically, do not run `agent.database.migrations`, `agent.run_ingestion --stage store`, `agent.run_ingestion` (default `all`), or non-local `--stage summarize` against production Neon without explicit user authorization.
6. **Verify scoped execution after approval.** When a database operation is explicitly approved, execute only that specifically approved operation and run read-only verification afterward.
7. **Never expose secrets.** Never print, log, or commit `DATABASE_URL`, `GEMINI_API_KEY`, `.env`, or credential values.
8. **Preserve the reference quiz engine.** Do not alter `apps/ai-models/quiz-engine_reference/` or its authoritative EMA `skill_levels` calculation (`decide_next_question`, `record_attempt`).
