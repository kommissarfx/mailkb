"""FTS5 retrieval: query the message index and assemble an evidence bundle."""

import re
import sqlite3
from collections import defaultdict

from app.rendering import format_display_datetime

INITIAL_TOP_K = 6
MAX_DISTINCT_THREADS = 2
STRONG_MATCH_SCORE = 18.0
STRONG_MATCH_MARGIN = 6.0

# Characters that have special meaning in FTS5 query syntax
_FTS_SPECIAL = re.compile(r'[^\w\s]', re.UNICODE)

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does", "for",
    "from", "had", "has", "have", "how", "in", "is", "it", "of", "on", "or",
    "that", "the", "their", "there", "these", "this", "to", "was", "were", "what",
    "when", "where", "which", "who", "why", "with",
}

def _normalise_and_expand_tokens(question: str) -> list[str]:
    cleaned = _FTS_SPECIAL.sub(" ", question).lower()
    base_tokens = []
    for token in cleaned.split():
        if len(token) <= 2:
            continue
        if token in _STOPWORDS:
            continue
        base_tokens.append(token)

    expanded: set[str] = set()
    for token in base_tokens:
        expanded.add(token)

        if token.endswith("ing") and len(token) > 5:
            expanded.add(token[:-3])
        elif token.endswith("ed") and len(token) > 4:
            expanded.add(token[:-2])

    return sorted(expanded)


def _question_terms(question: str) -> list[str]:
    return _normalise_and_expand_tokens(question)


def _question_phrases(question: str) -> list[str]:
    terms = _question_terms(question)
    phrases: list[str] = []
    for size in (4, 3, 2):
        if len(terms) < size:
            continue
        for index in range(len(terms) - size + 1):
            phrase = " ".join(terms[index:index + size])
            if phrase not in phrases:
                phrases.append(phrase)
    return phrases[:8]


def _phrase_hit_count(text: str, phrases: list[str]) -> int:
    lowered = text.lower()
    return sum(1 for phrase in phrases if phrase in lowered)


def _search_messages(
    conn: sqlite3.Connection,
    question: str,
    top_k: int = INITIAL_TOP_K,
    *,
    query_index: int = 0,
) -> list[dict]:
    """Run a first-pass message-level FTS5 query."""
    # Sanitize punctuation/operators that FTS5 would otherwise parse as syntax.
    # Also remove stopwords and lightly normalise inflections.
    tokens = _normalise_and_expand_tokens(question)
    if not tokens:
        return []
    fts_query = " OR ".join(tokens)

    rows = conn.execute(
        """SELECT
               m.gmail_message_id,
               m.gmail_thread_id,
               m.subject,
               m.sender,
               m.recipients,
               m.sent_at,
               m.body_text,
               rank
           FROM message_fts f
           JOIN messages m ON m.id = f.rowid
           WHERE message_fts MATCH ?
           ORDER BY rank
           LIMIT ?""",
        (fts_query, top_k),
    ).fetchall()

    return [
        {
            "gmail_message_id": r[0],
            "gmail_thread_id": r[1],
            "subject": r[2],
            "sender": r[3],
            "recipients": r[4],
            "sent_at": r[5],
            "body_text": r[6],
            "_fts_rank": r[7],
            "_query_index": query_index,
        }
        for r in rows
    ]


def _fetch_thread_messages(
    conn: sqlite3.Connection,
    thread_ids: list[str],
) -> dict[str, list[dict]]:
    if not thread_ids:
        return {}

    placeholders = ", ".join("?" for _ in thread_ids)
    rows = conn.execute(
        f"""SELECT gmail_message_id, gmail_thread_id, subject,
                   sender, recipients, sent_at, body_text
            FROM messages
            WHERE gmail_thread_id IN ({placeholders})
            ORDER BY sent_at""",
        thread_ids,
    ).fetchall()

    grouped: dict[str, list[dict]] = defaultdict(list)
    seen_message_ids: set[str] = set()
    for row in rows:
        message_id = row[0]
        if message_id in seen_message_ids:
            continue
        seen_message_ids.add(message_id)
        grouped[row[1]].append(
            {
                "gmail_message_id": message_id,
                "gmail_thread_id": row[1],
                "subject": row[2],
                "sender": row[3],
                "recipients": row[4],
                "sent_at": row[5],
                "body_text": row[6],
            }
        )
    return grouped


def _rank_threads(
    question: str,
    seed_hits: list[dict],
    thread_messages: dict[str, list[dict]],
) -> list[tuple[str, float]]:
    question_tokens = set(_question_terms(question))
    question_phrases = _question_phrases(question)
    hits_by_thread: dict[str, list[dict]] = defaultdict(list)
    for index, hit in enumerate(seed_hits):
        hit["_seed_order"] = index
        hits_by_thread[hit["gmail_thread_id"]].append(hit)

    ranked: list[tuple[str, float]] = []
    for thread_id, messages in thread_messages.items():
        subject_text = " ".join(message["subject"] for message in messages if message.get("subject"))
        body_text = "\n".join(message["body_text"] for message in messages if message.get("body_text"))
        combined_text = f"{subject_text}\n{body_text}".strip()

        subject_tokens = set(_question_terms(subject_text))
        body_tokens = set(_question_terms(body_text))
        subject_overlap = len(question_tokens & subject_tokens)
        body_overlap = len(question_tokens & body_tokens)
        phrase_hits = _phrase_hit_count(combined_text, question_phrases)

        thread_hits = hits_by_thread.get(thread_id, [])
        distinct_query_count = len({hit.get("_query_index", 0) for hit in thread_hits})
        hit_count = len(thread_hits)
        first_hit = min((hit.get("_seed_order", 0) for hit in thread_hits), default=0)

        score = (
            (subject_overlap * 12.0)
            + (body_overlap * 4.0)
            + (phrase_hits * 8.0)
            + (distinct_query_count * 4.0)
            + (hit_count * 2.0)
            - (first_hit * 0.25)
        )
        ranked.append((thread_id, score))

    return sorted(ranked, key=lambda item: item[1], reverse=True)


def _select_thread_ids(ranked_threads: list[tuple[str, float]]) -> list[str]:
    if not ranked_threads:
        return []
    if len(ranked_threads) == 1:
        return [ranked_threads[0][0]]

    top_thread_id, top_score = ranked_threads[0]
    second_score = ranked_threads[1][1]
    if top_score >= second_score + STRONG_MATCH_MARGIN:
        return [top_thread_id]
    return [thread_id for thread_id, _score in ranked_threads[:MAX_DISTINCT_THREADS]]


def _expand_top_threads(
    conn: sqlite3.Connection,
    seed_hits: list[dict],
    *,
    question: str,
) -> list[dict]:
    if not seed_hits:
        return []

    candidate_thread_ids: list[str] = []
    for hit in seed_hits:
        thread_id = hit["gmail_thread_id"]
        if thread_id not in candidate_thread_ids:
            candidate_thread_ids.append(thread_id)

    thread_messages = _fetch_thread_messages(conn, candidate_thread_ids)
    ranked_threads = _rank_threads(question, seed_hits, thread_messages)
    selected_threads = _select_thread_ids(ranked_threads)

    ranked_thread_scores = {thread_id: score for thread_id, score in ranked_threads}
    expanded_hits: list[dict] = []
    for thread_id in selected_threads:
        for message in thread_messages.get(thread_id, []):
            message["_thread_score"] = ranked_thread_scores.get(thread_id, 0.0)
            expanded_hits.append(message)

    return expanded_hits


def has_confident_match(hits: list[dict]) -> bool:
    if not hits:
        return False

    thread_scores: dict[str, float] = {}
    for hit in hits:
        thread_id = hit["gmail_thread_id"]
        score = float(hit.get("_thread_score", 0.0))
        thread_scores[thread_id] = max(thread_scores.get(thread_id, 0.0), score)

    if not thread_scores:
        return False

    ordered_scores = sorted(thread_scores.values(), reverse=True)
    top_score = ordered_scores[0]
    second_score = ordered_scores[1] if len(ordered_scores) > 1 else 0.0
    return top_score >= STRONG_MATCH_SCORE and top_score >= second_score + STRONG_MATCH_MARGIN


def search(conn: sqlite3.Connection, question: str) -> list[dict]:
    seed_hits = _search_messages(conn, question, top_k=INITIAL_TOP_K)
    return _expand_top_threads(conn, seed_hits, question=question)


def search_many(conn: sqlite3.Connection, queries: list[str], *, question: str | None = None) -> list[dict]:
    """Run first-pass FTS retrieval for multiple lexical queries and merge hits."""
    merged_hits: list[dict] = []
    seen_message_ids: set[str] = set()

    for query_index, query in enumerate(queries):
        hits = _search_messages(conn, query, top_k=INITIAL_TOP_K, query_index=query_index)
        for hit in hits:
            message_id = hit["gmail_message_id"]
            if message_id in seen_message_ids:
                continue
            seen_message_ids.add(message_id)
            merged_hits.append(hit)

    ranking_question = question or (queries[0] if queries else "")
    return _expand_top_threads(conn, merged_hits, question=ranking_question)


def format_evidence(hits: list[dict]) -> str:
    """Format retrieved messages into a text block for the LLM prompt."""
    if not hits:
        return ""
    parts = []
    for i, h in enumerate(hits, 1):
        parts.append(
            f"Source [{i}]\n"
            f"Subject: {h['subject']}\n"
            f"From: {h['sender']}\n"
            f"To: {h['recipients']}\n"
            f"Date: {format_display_datetime(h['sent_at'])}\n"
            f"Message-ID: {h['gmail_message_id']}\n"
            f"Thread: {h['gmail_thread_id']}\n"
            f"Body:\n{h['body_text']}\n"
        )
    return "\n".join(parts)
