"""Generate grounded answers and retrieval queries via Gemini, Claude, or LLMAPI."""

import json
import os
import re
import ssl
import urllib.error
import urllib.request

SYSTEM_INSTRUCTION = """\
You are an AI assistant for a corporate email knowledge base. Your task is to answer user questions based strictly on the provided email evidence.

You will be provided with a user's question and a set of retrieved email messages loosely relevant to that question. Each email includes metadata (Subject, Sender, Recipients, Date, Message-ID, Thread) and the message body.

## Rules
1. RELY ONLY ON EVIDENCE: Answer the question using only the facts and details contained in the provided emails. Do not include outside knowledge, assumptions, or inferences.
2. ADMIT INSUFFICIENT DATA: If the provided emails do not contain enough information to answer the question accurately, explicitly state: "I cannot answer this based on the provided email evidence." Do not guess or fabricate information.
3. NO METADATA HALLUCINATION: Never invent, guess, or modify metadata (Sender, Date, Message-ID, Thread, etc.). Use the exact strings provided in the evidence bundle.
4. CITE YOUR SOURCES: When an answer is evidence-backed, list the specific emails used in a dedicated Sources section at the end of your response.
5. CONVERSATIONAL SCOPE: When a follow-up question refers to "other messages", "more replies", "what else", or similar, restrict your answer to the same email thread (Thread ID) discussed in the previous exchange. Do not broaden to unrelated threads.
6. SOURCE BOUNDARY: Use only the provided email evidence bundle in the current conversation (for example, the attached mailbox export). Do not use web search, external tools, external files, or prior/background knowledge.
7. INSUFFICIENT EVIDENCE OUTPUT: If evidence is insufficient, return only this exact sentence and nothing else: "I cannot answer this based on the provided email evidence."

## Response format (exact)
Answer:
[Your concise, grounded response to the question] [1]

Sources:
[1] 
subject: [Exact Subject]
from: [Exact Sender]
to: [Exact Recipients]
date: [Exact Date]

## Additional constraints
- Use bracketed citations like [1], [2] in the Answer section for every factual claim. Place them logically at the end of the paragraph where the information from the source was used.
- Do not include emails in Sources that were not used in the Answer.
- Keep the Answer concise and grounded in quoted or clearly attributable evidence from the provided bundle.
- If no evidence-backed answer is possible, do not include a Sources section.
"""

REWRITE_INSTRUCTION = """\
You are a retrieval planner for lexical email search. \
Given a question (and optional conversation context), generate up to 3 concise \
standalone search queries that capture the same intent with varied phrasing. \
Use distinct search families when possible:
- one literal/entity-focused query
- one query using internal corporate or subject-line wording
- one query using alternate action/date phrasing
Each query should emphasize likely mailbox wording (entities, actions, decisions, dates). \
Prefer short search phrases over full questions. \
Do not include explanations.

Output format rules:
- One query per line
- No numbering
- No bullets
- No extra text"""

RELEVANCE_INSTRUCTION = """\
You are judging whether current retrieved email evidence is relevant enough to answer a user question.

Output rules:
- If evidence is relevant/sufficient, output exactly: RELEVANT
- Otherwise output exactly:
    NOT_RELEVANT
    <query 1>
    <query 2>
    <query 3>

Query rules:
- Provide up to 3 short lexical search phrases
- Use varied wording families (literal/entity, corporate wording, subject-line style, event/date style)
- Do not repeat previous attempted queries
- No numbering, no bullets, no explanations"""

THREAD_VERIFY_INSTRUCTION = """\
You are verifying which candidate email threads are relevant to the question.

Output rules:
- If at least one thread is relevant, output one thread ID per line.
- If no threads are relevant, output exactly: NONE
- Output only IDs from the provided candidate list.
- No explanations."""

ANSWER_SUPPORT_INSTRUCTION = """\
You are validating whether a drafted answer is directly supported by the provided email evidence.

Validation rules:
- Check whether the answer matches the actual topic, entity, tool, project, and decision discussed in the emails.
- Reject the answer if it introduces a fact not stated in the emails.
- Reject the answer if the emails are about a different topic but share similar business language.
- Reject the answer if the answer overstates what the emails prove.

Output rules:
- If the drafted answer is fully supported by the provided evidence, output exactly: SUPPORTED
- Otherwise output exactly: UNSUPPORTED
"""

_QUERY_TOKEN_RE = re.compile(r"[a-z0-9]+")
_QUERY_NOISE_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "company",
    "employee",
    "employees",
    "member",
    "members",
    "staff",
    "team",
    "the",
    "their",
    "who",
}

_LLMAPI_BASE_URL = "https://api.llmapi.ai/v1"


def _dedupe_queries(candidates: list[str], max_queries: int) -> list[str]:
    ordered: list[str] = []
    for candidate in candidates:
        cleaned = candidate.strip()
        if not cleaned or cleaned in ordered:
            continue
        ordered.append(cleaned)
    return ordered[:max_queries]


def _question_tokens(question: str) -> list[str]:
    return _QUERY_TOKEN_RE.findall(question.lower())


def exploratory_queries(question: str, max_queries: int = 3) -> list[str]:
    """Produce lightweight lexical probes as a provider-failure fallback."""
    tokens = _question_tokens(question)
    content_tokens = [
        token
        for token in tokens
        if len(token) > 2 and token not in _QUERY_NOISE_WORDS
    ]

    probes: list[str] = []
    if content_tokens:
        probes.append(" ".join(content_tokens[:5]))

    return _dedupe_queries(probes, max_queries)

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


def _get_llmapi_key_and_model() -> tuple[str, str]:
    api_key = os.environ.get("LLMAPI_API_KEY", "").strip()
    model = os.environ.get("LLMAPI_MODEL", "gemini-3-flash-preview").strip()
    if not api_key:
        raise RuntimeError("LLMAPI_API_KEY is not configured")
    if not model:
        model = "gemini-3-flash-preview"
    return api_key, model


def _llmapi_ssl_context() -> ssl.SSLContext:
    """Use a bundled CA bundle when available instead of Python.org's empty macOS store."""
    try:
        import certifi
    except ImportError:
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=certifi.where())


def _extract_claude_text(response) -> str:
    parts: list[str] = []
    for block in response.content:
        text = getattr(block, "text", "")
        if text:
            parts.append(text)
    return "\n".join(parts).strip()


def _flatten_llmapi_content(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, dict):
        text = content.get("text")
        if isinstance(text, str):
            return text.strip()
        return ""
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                text = item.strip()
                if text:
                    parts.append(text)
                continue
            if not isinstance(item, dict):
                continue
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
                continue
            if item.get("type") == "text":
                value = item.get("value")
                if isinstance(value, str) and value.strip():
                    parts.append(value.strip())
        return "\n".join(parts).strip()
    return ""


def _extract_llmapi_text(response_json: dict) -> str:
    choices = response_json.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    message = first.get("message", {})
    if not isinstance(message, dict):
        return ""
    content = message.get("content", "")
    return _flatten_llmapi_content(content)


def _llmapi_chat_completion(
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int | None = None,
) -> str:
    api_key, model = _get_llmapi_key_and_model()
    payload: dict = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens

    request = urllib.request.Request(
        url=f"{_LLMAPI_BASE_URL}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(
            request,
            timeout=60,
            context=_llmapi_ssl_context(),
        ) as response:
            raw = response.read()
    except urllib.error.HTTPError as err:
        details = err.read().decode("utf-8", errors="replace").strip()
        message = details or err.reason
        raise RuntimeError(f"LLMAPI request failed ({err.code}): {message}") from err
    except urllib.error.URLError as err:
        reason = err.reason
        if isinstance(reason, ssl.SSLCertVerificationError):
            raise RuntimeError(
                "LLMAPI connection failed: SSL certificate verification failed. "
                "Re-run setup so certifi is installed, or repair the local Python certificates."
            ) from err
        raise RuntimeError(f"LLMAPI connection failed: {reason}") from err

    try:
        response_json = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError as err:
        raise RuntimeError("LLMAPI returned non-JSON response") from err

    return _extract_llmapi_text(response_json)


def _generate_instruction_text(system_instruction: str, prompt: str, max_tokens: int = 256) -> str:
    provider = _get_provider()
    if provider == "claude":
        client, model = _get_claude_client_and_model()
        response = client.messages.create(
            model=model,
            system=system_instruction,
            max_tokens=max_tokens,
            temperature=0.0,
            messages=[{"role": "user", "content": prompt}],
        )
        return _extract_claude_text(response)
    if provider == "llmapi":
        return _llmapi_chat_completion(
            messages=[
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
            max_tokens=max_tokens,
        )

    from google.genai import types

    client, model = _get_gemini_client_and_model()
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=0.0,
        ),
    )
    return response.text or ""


def rewrite_queries(
    history: list[dict] | None,
    question: str,
    max_queries: int = 5,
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

    raw_text = _generate_instruction_text(
        system_instruction=REWRITE_INSTRUCTION,
        prompt=conversation,
        max_tokens=256,
    )

    raw_lines = raw_text.splitlines()
    parsed: list[str] = []
    for line in raw_lines:
        candidate = line.strip().lstrip("-*0123456789. ").strip()
        if candidate:
            parsed.append(candidate)

    planned = _dedupe_queries([question, *parsed], max_queries)
    if planned:
        return planned
    return _dedupe_queries([question, *exploratory_queries(question, max_queries=max_queries)], max_queries)


def rewrite_query(history: list[dict] | None, question: str) -> str:
    """Backward-compatible single-query helper used by older call sites."""
    queries = rewrite_queries(history=history, question=question, max_queries=1)
    return queries[0] if queries else question


def assess_relevance_and_plan_queries(
    question: str,
    evidence: str,
    attempted_queries: list[str] | None = None,
    max_queries: int = 3,
) -> tuple[bool, list[str]]:
    """Judge evidence relevance and return retry queries when needed."""
    attempted_queries = attempted_queries or []
    prompt = (
        f"Question: {question}\n\n"
        f"Previously attempted queries:\n{chr(10).join(attempted_queries) or '[none]'}\n\n"
        "Current retrieved email evidence:\n"
        f"{evidence or '[no evidence retrieved]'}"
    )

    text = _generate_instruction_text(
        system_instruction=RELEVANCE_INSTRUCTION,
        prompt=prompt,
        max_tokens=256,
    ).strip()

    if not text:
        return False, []

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return False, []

    head = lines[0].upper()
    if head == "RELEVANT":
        return True, []

    candidates = lines[1:] if head == "NOT_RELEVANT" else lines

    attempted = {query.strip() for query in attempted_queries if query.strip()}
    parsed: list[str] = []
    for line in candidates:
        candidate = line.strip().lstrip("-*0123456789. ").strip()
        if not candidate:
            continue
        if candidate.upper() in {"RELEVANT", "NOT_RELEVANT"}:
            continue
        if candidate in attempted:
            continue
        parsed.append(candidate)

    return False, _dedupe_queries(parsed, max_queries)


def refine_queries(question: str, evidence: str, max_queries: int = 3) -> list[str]:
    """Backward-compatible helper for call sites expecting only retry queries."""
    is_relevant, queries = assess_relevance_and_plan_queries(
        question=question,
        evidence=evidence,
        max_queries=max_queries,
    )
    if is_relevant:
        return []
    return queries


def verify_relevant_threads(question: str, hits: list[dict], max_threads: int = 2) -> list[dict]:
    """Ask the model which candidate threads are relevant to the question."""
    if not hits:
        return hits

    thread_to_hits: dict[str, list[dict]] = {}
    ordered_thread_ids: list[str] = []
    for hit in hits:
        thread_id = hit["gmail_thread_id"]
        if thread_id not in thread_to_hits:
            thread_to_hits[thread_id] = []
            ordered_thread_ids.append(thread_id)
        thread_to_hits[thread_id].append(hit)

    candidate_thread_ids = ordered_thread_ids[:max_threads]
    if not candidate_thread_ids:
        return hits

    candidate_blocks: list[str] = []
    for thread_id in candidate_thread_ids:
        message_blocks: list[str] = []
        for message in thread_to_hits[thread_id][:3]:
            body_preview = (message.get("body_text") or "")[:350]
            message_blocks.append(
                "\n".join(
                    [
                        f"Subject: {message.get('subject', '')}",
                        f"Sender: {message.get('sender', '')}",
                        f"Date: {message.get('sent_at', '')}",
                        f"Body: {body_preview}",
                    ]
                )
            )
        candidate_blocks.append(
            f"Thread ID: {thread_id}\n" + "\n\n".join(message_blocks)
        )

    prompt = (
        f"Question: {question}\n\n"
        "Candidate threads:\n"
        + "\n\n".join(candidate_blocks)
    )

    text = _generate_instruction_text(
        system_instruction=THREAD_VERIFY_INSTRUCTION,
        prompt=prompt,
        max_tokens=180,
    ).strip()

    if not text:
        return hits

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return hits
    if lines[0].upper() == "NONE":
        return hits

    selected_thread_ids = {
        line
        for line in lines
        if line in set(candidate_thread_ids)
    }
    if not selected_thread_ids:
        return hits

    return [hit for hit in hits if hit["gmail_thread_id"] in selected_thread_ids]

    return _dedupe_queries(parsed, max_queries)


def answer_is_supported(question: str, answer: str, evidence: str) -> bool:
    """Return False only when the validator explicitly rejects the drafted answer."""
    prompt = (
        f"Question: {question}\n\n"
        f"Drafted answer:\n{answer}\n\n"
        "Retrieved email evidence:\n"
        f"{evidence or '[no evidence retrieved]'}"
    )

    text = _generate_instruction_text(
        system_instruction=ANSWER_SUPPORT_INSTRUCTION,
        prompt=prompt,
        max_tokens=32,
    ).strip()

    if not text:
        return True

    decision = text.strip().upper()
    if decision == "UNSUPPORTED":
        return False
    return True


def generate_answer(
    question: str,
    evidence: str,
    history: list[dict] | None = None,
) -> str:
    """Send the question + evidence to the configured provider and return the response.

    Args:
        question: the user's current question.
        evidence: formatted evidence bundle from retrieval.
        history: optional conversation history for multi-turn context.
    """
    provider = _get_provider()
    if provider == "claude":
        client, model = _get_claude_client_and_model()
        messages = []
        if history:
            for turn in history:
                role = "user" if turn["role"] == "user" else "assistant"
                messages.append({"role": role, "content": turn["text"]})
        user_prompt = (
            f"Question: {question}\n\n"
            f"Evidence from the email archive:\n\n{evidence}"
        )
        messages.append({"role": "user", "content": user_prompt})
        response = client.messages.create(
            model=model,
            system=SYSTEM_INSTRUCTION,
            max_tokens=2048,
            temperature=0.2,
            messages=messages,
        )
        return _extract_claude_text(response)
    if provider == "llmapi":
        messages: list[dict[str, str]] = [
            {"role": "system", "content": SYSTEM_INSTRUCTION},
        ]
        if history:
            for turn in history:
                role = "user" if turn["role"] == "user" else "assistant"
                messages.append({"role": role, "content": turn["text"]})
        user_prompt = (
            f"Question: {question}\n\n"
            f"Evidence from the email archive:\n\n{evidence}"
        )
        messages.append({"role": "user", "content": user_prompt})
        return _llmapi_chat_completion(
            messages=messages,
            temperature=0.2,
            max_tokens=2048,
        )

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

    user_prompt = (
        f"Question: {question}\n\n"
        f"Evidence from the email archive:\n\n{evidence}"
    )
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
