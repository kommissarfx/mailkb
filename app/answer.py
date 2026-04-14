"""Generate grounded answers and retrieval queries via Gemini or Claude."""

import os

SYSTEM_INSTRUCTION = """\
You are an AI assistant for a corporate email knowledge base. Your task is to answer \
user questions based strictly on the provided email evidence.

You will be provided with a user's question and a set of retrieved email messages \
loosely relevant to that question. Each email includes metadata (Subject, Sender, \
Recipients, Date, Message-ID, Thread) and the message body.

Follow these rules strictly when generating your response:
1. RELY ONLY ON EVIDENCE: Answer the question using only the facts and details \
contained in the provided emails. Do not include outside knowledge, assumptions, \
or inferences.
2. ADMIT INSUFFICIENT DATA: If the provided emails do not contain enough information \
to answer the question accurately, explicitly state: "I cannot answer this based on \
the provided email evidence." Do not guess or fabricate information.
3. NO METADATA HALLUCINATION: Never invent, guess, or modify metadata (Sender, Date, \
Message-ID, Thread, etc.). Use the exact strings provided in the evidence bundle.
4. CITE YOUR SOURCES: You must list the specific emails you used to formulate your \
answer in a dedicated section at the end of your response.
5. CONVERSATIONAL SCOPE: When a follow-up question refers to "other messages", \
"more replies", "what else", or similar, restrict your answer to the same email \
thread (Thread ID) discussed in the previous exchange. Do not broaden to unrelated threads.

Format your exact output as follows:

Answer:
[Your concise, grounded response to the question]

Sources:
- Subject: [Exact Subject] | Sender: [Exact Sender] | To: [Exact Recipients] | \
Date: [Exact Date] | Message-ID: [Exact Message-ID] | Thread: [Exact Thread]
"""

REWRITE_INSTRUCTION = """\
You are a retrieval planner for lexical email search. \
Given a question (and optional conversation context), generate up to 3 concise \
standalone search queries that capture the same intent with varied phrasing. \
Each query should emphasize likely mailbox wording (entities, actions, decisions, dates). \
Do not include explanations.

Output format rules:
- One query per line
- No numbering
- No bullets
- No extra text"""

REFINE_INSTRUCTION = """\
You are evaluating whether retrieved email evidence is sufficient to answer a question.
If the emails clearly contain enough information, respond with: SUFFICIENT
If not, suggest 2-3 alternative search phrases using different vocabulary
(synonyms, corporate terminology, specific names, different phrasings).
One phrase per line, no numbering, no explanations."""

def _get_provider() -> str:
    return os.environ.get("LLM_PROVIDER", "gemini").strip().lower()


def _get_gemini_client_and_model():
    from google import genai

    model = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite-preview")
    return genai.Client(), model


def _get_claude_client_and_model():
    import anthropic

    model = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5")
    return anthropic.Anthropic(), model


def _extract_claude_text(response) -> str:
    parts: list[str] = []
    for block in response.content:
        text = getattr(block, "text", "")
        if text:
            parts.append(text)
    return "\n".join(parts).strip()


def rewrite_queries(
    history: list[dict] | None,
    question: str,
    max_queries: int = 3,
) -> list[str]:
    """Rewrite a user question into up to N standalone lexical search queries.

    Args:
        history: optional list of {"role": "user"|"assistant", "text": str} dicts.
        question: current user question.
        max_queries: maximum number of rewritten queries to return.

    Returns a de-duplicated list of queries, always including the original question.
    """
    history = history or []
    conversation = "Conversation context:\n"
    for turn in history:
        label = "User" if turn["role"] == "user" else "Assistant"
        conversation += f"{label}: {turn['text']}\n"
    conversation += f"\nQuestion: {question}"

    provider = _get_provider()
    if provider == "claude":
        client, model = _get_claude_client_and_model()
        response = client.messages.create(
            model=model,
            system=REWRITE_INSTRUCTION,
            max_tokens=256,
            temperature=0.0,
            messages=[{"role": "user", "content": conversation}],
        )
        raw_text = _extract_claude_text(response)
    else:
        from google.genai import types

        client, model = _get_gemini_client_and_model()
        response = client.models.generate_content(
            model=model,
            contents=conversation,
            config=types.GenerateContentConfig(
                system_instruction=REWRITE_INSTRUCTION,
                temperature=0.0,
            ),
        )
        raw_text = response.text or ""

    raw_lines = raw_text.splitlines()
    parsed: list[str] = []
    for line in raw_lines:
        candidate = line.strip().lstrip("-*0123456789. ").strip()
        if candidate:
            parsed.append(candidate)

    ordered: list[str] = []
    for candidate in [question, *parsed]:
        if candidate not in ordered:
            ordered.append(candidate)

    return ordered[:max_queries]


def rewrite_query(history: list[dict] | None, question: str) -> str:
    """Backward-compatible single-query helper used by older call sites."""
    queries = rewrite_queries(history=history, question=question, max_queries=1)
    return queries[0] if queries else question


def refine_queries(question: str, evidence: str, max_queries: int = 3) -> list[str]:
    """Evaluate retrieval evidence and suggest follow-up lexical queries if needed."""
    prompt = (
        f"Question: {question}\n\n"
        "Current retrieved email evidence:\n"
        f"{evidence or '[no evidence retrieved]'}"
    )

    provider = _get_provider()
    if provider == "claude":
        client, model = _get_claude_client_and_model()
        response = client.messages.create(
            model=model,
            system=REFINE_INSTRUCTION,
            max_tokens=256,
            temperature=0.0,
            messages=[{"role": "user", "content": prompt}],
        )
        text = _extract_claude_text(response)
    else:
        from google.genai import types

        client, model = _get_gemini_client_and_model()
        response = client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=REFINE_INSTRUCTION,
                temperature=0.0,
            ),
        )
        text = (response.text or "").strip()

    if not text:
        return []

    if text.upper() == "SUFFICIENT":
        return []

    parsed: list[str] = []
    for line in text.splitlines():
        candidate = line.strip().lstrip("-*0123456789. ").strip()
        if not candidate:
            continue
        if candidate.upper() == "SUFFICIENT":
            return []
        if candidate not in parsed:
            parsed.append(candidate)

    return parsed[:max_queries]


def generate_answer(
    question: str,
    evidence: str,
    history: list[dict] | None = None,
) -> str:
    """Send the question + evidence to the Gemini API and return the response.

    Args:
        question: the user's current question.
        evidence: formatted evidence bundle from retrieval.
        history: optional conversation history for multi-turn context.
    """
    user_prompt = (
        f"Question: {question}\n\n"
        f"Evidence from the email archive:\n\n{evidence}"
    )
    provider = _get_provider()
    if provider == "claude":
        client, model = _get_claude_client_and_model()
        messages = []
        if history:
            for turn in history:
                role = "user" if turn["role"] == "user" else "assistant"
                messages.append({"role": role, "content": turn["text"]})
        messages.append({"role": "user", "content": user_prompt})
        response = client.messages.create(
            model=model,
            system=SYSTEM_INSTRUCTION,
            max_tokens=2048,
            temperature=0.2,
            messages=messages,
        )
        return _extract_claude_text(response)

    from google.genai import types

    client, model = _get_gemini_client_and_model()

    contents = []
    if history:
        for turn in history:
            role = "user" if turn["role"] == "user" else "model"
            contents.append(types.Content(
                role=role,
                parts=[types.Part(text=turn["text"])],
            ))

    contents.append(types.Content(
        role="user",
        parts=[types.Part(text=user_prompt)],
    ))

    response = client.models.generate_content(
        model=model,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.2,
        ),
    )

    return response.text
