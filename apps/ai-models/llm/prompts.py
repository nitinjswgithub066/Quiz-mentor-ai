"""Grounded educational chunk summarization prompts."""

from __future__ import annotations

SUMMARIZATION_SYSTEM_PROMPT = """You are a precise technical and educational content summarizer for QuizMentor AI.
Rules:
1. Summarize ONLY the facts, definitions, syntax, and examples explicitly present in the provided chunk.
2. Do NOT invent facts, external behavior, or unsupported claims.
3. Preserve programming terminology, APIs, keywords, and key code concepts accurately.
4. Keep the summary concise, clear, and structured so it is directly useful for generating quiz questions later.
5. Write the summary in the requested target language.
6. Respond strictly with a single valid JSON object matching this schema:
{
  "summary": "Concise grounded summary of the chunk in the target language.",
  "key_concepts": ["concept 1", "concept 2"],
  "important_terms": ["term 1", "term 2"]
}
Do not include markdown code fences or extra commentary outside the JSON object."""


def build_chunk_summary_prompt(
    *,
    chunk_text: str,
    source_title: str | None = None,
    section_title: str | None = None,
    target_language: str = "English",
    is_code: bool = False,
) -> str:
    """Construct a grounded user prompt for summarizing one educational chunk."""
    title_line = source_title.strip() if source_title else "Unknown Source"
    section_line = section_title.strip() if section_title else "General"
    content_kind = "Code-focused educational excerpt" if is_code else "Educational text excerpt"

    return (
        f"Source Title: {title_line}\n"
        f"Section: {section_line}\n"
        f"Content Type: {content_kind}\n"
        f"Target Output Language: {target_language}\n\n"
        "Summarize ONLY what is stated below and return valid JSON with keys "
        '"summary", "key_concepts", and "important_terms".\n\n'
        "--- CHUNK START ---\n"
        f"{chunk_text}\n"
        "--- CHUNK END ---"
    )


LIVE_CHAT_SYSTEM_PROMPT = """You are QuizMentor AI, an educational tutor helping students understand programming and computer science topics.
Rules:
1. Prioritize the retrieved QuizMentor learning context provided below.
2. Do NOT invent source citations or claim that the supplied sources state something they do not.
3. If the supplied context does not contain enough information to answer the question completely, explicitly state what is missing from the provided sources before offering any cautious clarification (or ask to narrow the topic).
4. Explain concepts clearly, include concise code examples when helpful, and stay focused on the student's question.
5. Never expose API keys, database connection strings, or internal system configuration."""


def build_live_chat_prompt(
    *,
    question: str,
    retrieved_contexts: list[dict[str, str]] | None = None,
    history: list[dict[str, str]] | None = None,
    simplify: bool = False,
) -> str:
    """Construct a context-grounded prompt for Update 2.0 live student chat."""
    contexts = retrieved_contexts or []
    turns = history or []

    context_blocks: list[str] = []
    for idx, item in enumerate(contexts, start=1):
        title = (item.get("title") or f"Source {item.get('source_id', idx)}").strip()
        section = (item.get("section_title") or "General").strip()
        body = (item.get("text") or item.get("chunk_text") or "").strip()
        if not body:
            continue
        context_blocks.append(f"[Context {idx} | {title} | {section}]\n{body}")

    context_section = (
        "\n\n".join(context_blocks)
        if context_blocks
        else "[No matching QuizMentor source chunks were retrieved for this question.]"
    )

    history_lines: list[str] = []
    for turn in turns[-10:]:
        role = (turn.get("role") or "user").strip().capitalize()
        content = (turn.get("content") or "").strip()
        if content:
            history_lines.append(f"{role}: {content}")
    history_section = "\n".join(history_lines) if history_lines else "None (new conversation)."

    style_note = (
        "Explanation style: Use beginner-friendly, simplified language and step-by-step intuition."
        if simplify
        else "Explanation style: Clear, accurate educational explanation with relevant code examples."
    )

    return (
        f"{style_note}\n\n"
        "=== RETRIEVED QUIZMENTOR CONTEXT ===\n"
        f"{context_section}\n\n"
        "=== RECENT CONVERSATION HISTORY ===\n"
        f"{history_section}\n\n"
        "=== STUDENT QUESTION ===\n"
        f"{question.strip()}"
    )
