"""FTS5 retrieval: query the message index and assemble an evidence bundle."""

import re
import sqlite3

from app.rendering import format_display_datetime

INITIAL_TOP_K = 6
MAX_DISTINCT_THREADS = 2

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


def _search_messages(conn: sqlite3.Connection, question: str, top_k: int = INITIAL_TOP_K) -> list[dict]:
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
        }
        for r in rows
    ]


def _expand_top_threads(conn: sqlite3.Connection, seed_hits: list[dict]) -> list[dict]:
    if not seed_hits:
        return []

    # Expand to the top distinct threads so answers see full local thread context.
    thread_scores: dict[str, int] = {}
    first_seen_index: dict[str, int] = {}
    for idx, hit in enumerate(seed_hits):
        thread_id = hit["gmail_thread_id"]
        thread_scores[thread_id] = thread_scores.get(thread_id, 0) + 1
        if thread_id not in first_seen_index:
            first_seen_index[thread_id] = idx

    selected_threads = sorted(
        thread_scores.keys(),
        key=lambda thread_id: (-thread_scores[thread_id], first_seen_index[thread_id]),
    )[:MAX_DISTINCT_THREADS]

    if not selected_threads:
        return []

    placeholders = ", ".join("?" for _ in selected_threads)
    rows = conn.execute(
        f"""SELECT gmail_message_id, gmail_thread_id, subject,
                   sender, recipients, sent_at, body_text
            FROM messages
            WHERE gmail_thread_id IN ({placeholders})
            ORDER BY sent_at""",
        selected_threads,
    ).fetchall()

    deduped: list[dict] = []
    seen_message_ids: set[str] = set()
    for r in rows:
        message_id = r[0]
        if message_id in seen_message_ids:
            continue
        seen_message_ids.add(message_id)
        deduped.append(
            {
                "gmail_message_id": message_id,
                "gmail_thread_id": r[1],
                "subject": r[2],
                "sender": r[3],
                "recipients": r[4],
                "sent_at": r[5],
                "body_text": r[6],
            }
        )

    return deduped


def search(conn: sqlite3.Connection, question: str) -> list[dict]:
    seed_hits = _search_messages(conn, question, top_k=INITIAL_TOP_K)
    return _expand_top_threads(conn, seed_hits)


def search_many(conn: sqlite3.Connection, queries: list[str]) -> list[dict]:
    """Run first-pass FTS retrieval for multiple lexical queries and merge hits."""
    merged_hits: list[dict] = []
    seen_message_ids: set[str] = set()

    for query in queries:
        hits = _search_messages(conn, query, top_k=INITIAL_TOP_K)
        for hit in hits:
            message_id = hit["gmail_message_id"]
            if message_id in seen_message_ids:
                continue
            seen_message_ids.add(message_id)
            merged_hits.append(hit)

    return _expand_top_threads(conn, merged_hits)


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
