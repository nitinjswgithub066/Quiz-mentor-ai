# Quiz Mentor

**An AI-powered quiz platform that actually adapts to you** — not a static
question bank, a mentor that learns what you're weak at and focuses there.

## The problem

Most coding quiz sites give everyone the same questions regardless of
skill. A beginner in Python gets steamrolled by the same quiz an expert gets; an
expert gets bored repeating basics they already know. Almost none of them track
your ability *across multiple languages at once* and use that to decide what to
ask you next.

## What Quiz Mentor does

1. **Profiles you first.** Your first ~30 questions are beginner-level,
   spread randomly across every supported language (Python, Java, C,
   HTML, CSS, JavaScript, and growing). This builds a picture of where
   you're strong and where you're not, without assuming anything upfront.
2. **Adapts after that.** Once your profile exists, Quiz Mentor starts
   asking more questions in your *weaker* languages, and raises the
   difficulty as you prove you're ready — like a tutor who notices you're
   solid in Python but shaky in C, and adjusts the session accordingly.
3. **Draws on real reference material.** Questions aren't just generated
   from nothing — they're grounded in uploaded books, docs, past papers,
   and datasets, so the content stays accurate and can keep growing as
   more material is added.

## Why it's useful

- **Students** get practice that targets their actual gaps instead of
  reviewing what they already know.
- **Job seekers / interview prep** get a quiz that gets harder as they
  improve, instead of staying static.
- **Self-taught developers** get an honest signal on which languages
  need more attention, across their whole skill set rather than one at
  a time.

## Architectural & Design Docs

Specification diagrams and workflows are under [`docs/`](file:///./docs):

1. [**System Architecture**](file:///./docs/architecture.md) — Monorepo layers (`apps/web`, `apps/api`, `apps/ai-models`) and data flow.
2. [**Workflows**](file:///./docs/workflows.md) — Initial profiling/assessment, adaptive loop, and planned RAG ingestion pipeline.

## Monorepo Layout

```text
QuizMentor/
├── .github/
│   └── workflows/
│       └── ci.yml                # CI workflow for AI engine verification
├── apps/
│   ├── api/                      # Backend API & session/auth orchestration
│   ├── web/                      # Frontend web application
│   └── ai-models/                # AI engine & agent modules
│       ├── agent/                # Agent orchestration layer (scaffold)
│       └── quiz-engine/          # Adaptive memory model, trials, & ML roadmap
│           ├── app/              # Core logic, question bank, SQLite persistence
│           ├── ml/               # Correctness predictor architecture & roadmap
│           ├── quiz_cli.py       # Interactive CLI trial (v0)
│           ├── trial_run.py      # Simulated memory trial (v0)
│           ├── m_quiz_cli.py     # Interactive CLI trial (skill_score pipeline)
│           ├── m_trial_run.py    # Simulated assessment + adaptive trial
│           └── Development_README.md
├── packages/
│   └── shared/                   # Shared contracts/schemas placeholder
├── docs/                         # System architecture & workflow specs
├── .env.example                  # Environment variables template
├── .gitignore                    # Root ignore rules
└── README.md                     # Project overview
```

## How it works (high level)

```mermaid
flowchart TD
    U[User] -->|Answers questions| F[Frontend - apps/web]
    F -->|Submit answer / request question| B[Backend - apps/api]

    B -->|Read and write user progress| DB[(User and Attempt DB)]
    B -->|Send user profile and attempt context| AI[AI Engine & Agent - apps/ai-models]

    AI -->|Read supporting content| REF[(Reference DB<br/>Books, PDFs, links)]
    AI -->|Generate next question| LLM[LLM]
    REF --> AI
    LLM --> AI

    AI -->|Return adaptive question| B
    B -->|Deliver question and feedback| F
    F -->|Show next question| U
```

The **Backend** (`apps/api`) owns users, sessions, and auth (Firebase). The
**AI-Engine** (`apps/ai-models/quiz-engine` + `apps/ai-models/agent`) owns
deciding what to ask and generating it, using a combination of a per-user skill
memory and reference material via retrieval-augmented generation (RAG) — no
model is trained from scratch; it's prompting an LLM with the right context
each time, which is what keeps it able to incorporate new uploaded material
immediately.

## Project status

Early-stage, actively being prototyped. Target for the first working
version (VR1) is **mid-December**. The AI-engine's core decision logic
and a basic question-delivery loop are built and tested; question
generation via LLM, the reference ingestion pipeline, and the backend/
frontend integration are in progress.

## Branch structure

- `features/ai-models` → all AI-engine development
- `development/...` → integration of AI-engine + backend + frontend work
- `main` → stable, working releases only

Work starts in a feature branch, merges into `development` once it's
stable, and only reaches `main` once it's verified working end to end.
Backend and frontend will get their own feature branches following the same
pattern as the project grows.

## Contributing / getting started

See [Development_README.md](file:///./apps/ai-models/quiz-engine/Development_README.md)
for how the AI-engine is structured and how to run its current test scripts:

```bash
cd apps/ai-models/quiz-engine
python trial_run.py
python m_trial_run.py
```
