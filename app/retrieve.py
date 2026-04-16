"""FTS5 retrieval: query the message index and assemble an evidence bundle."""

import logging
import re
import sqlite3
from collections import defaultdict

import snowballstemmer

from app.rendering import format_display_datetime

logger = logging.getLogger(__name__)
_stemmer = snowballstemmer.stemmer("english")

INITIAL_TOP_K = 6
SYNTHESIS_TOP_K = 12
MAX_DISTINCT_THREADS = 2
MAX_SYNTHESIS_THREADS = 5
STRONG_MATCH_SCORE = 18.0
STRONG_MATCH_MARGIN = 6.0

# Characters that have special meaning in FTS5 query syntax
_FTS_SPECIAL = re.compile(r'[^\w\s]', re.UNICODE)

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does", "for",
    "from", "had", "has", "have", "how", "in", "is", "it", "of", "on", "or",
    "company", "employee", "employees", "member", "members", "staff", "team",
    "that", "the", "their", "there", "these", "this", "to", "was", "were", "what",
    "when", "where", "which", "who", "why", "with",
}

# Common English irregular verb forms → base form.
# Standard linguistic lemmatization, not domain-specific synonym mapping.
_IRREGULAR_BASE = {
    "left": "leave", "went": "go", "gone": "go", "came": "come",
    "took": "take", "taken": "take", "gave": "give", "given": "give",
    "made": "make", "said": "say", "told": "tell", "sent": "send",
    "built": "build", "bought": "buy", "thought": "think",
    "brought": "bring", "chose": "choose", "chosen": "choose",
    "began": "begin", "begun": "begin", "ran": "run",
    "wrote": "write", "written": "write", "spoke": "speak",
    "spoken": "speak", "broke": "break", "broken": "break",
    "held": "hold", "kept": "keep", "led": "lead", "met": "meet",
    "paid": "pay", "spent": "spend",
}

_DATE_PHRASE_RE = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{1,2}(?:,\s*\d{4})?\b",
    re.IGNORECASE,
)
_QUARTER_RE = re.compile(r"\bq[1-4]\s+20\d{2}\b", re.IGNORECASE)
_MONEY_RE = re.compile(r"\$\d[\d,]*(?:\.\d+)?")
_DOT_IDENTIFIER_RE = re.compile(r"\b[a-z0-9][a-z0-9.-]+\.[a-z]{2,}\b", re.IGNORECASE)
_ALNUM_PHRASE_RE = re.compile(r"\b[a-z][a-z0-9+-]*\s+\d{1,4}\b", re.IGNORECASE)

# Maps full month names to (abbreviation, numeric month) for date-format expansion.
_MONTH_NAMES = {
    "january": ("Jan", "1"), "february": ("Feb", "2"), "march": ("Mar", "3"),
    "april": ("Apr", "4"), "may": ("May", "5"), "june": ("Jun", "6"),
    "july": ("Jul", "7"), "august": ("Aug", "8"), "september": ("Sep", "9"),
    "october": ("Oct", "10"), "november": ("Nov", "11"), "december": ("Dec", "12"),
}

# Regex to find "Month DD" patterns for date expansion.
_FULL_DATE_RE = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|november|december)\s+(\d{1,2})\b",
    re.IGNORECASE,
)

# Patterns that indicate a comparison/diff question needing topic decomposition.
_COMPARISON_RE = re.compile(
    r"(?:what changed|what.*differ|compare|difference between|from the .+ to the)",
    re.IGNORECASE,
)
_COMPARISON_SPLIT_RE = re.compile(
    r"\bfrom\s+(?:the\s+)?(.+?)\s+to\s+(?:the\s+)?(.+?)\s*[?.]?$",
    re.IGNORECASE,
)

_SYNTHESIS_PREFIXES = (
    "compare ",
    "summarize ",
    "summarise ",
    "list ",
    "pull together ",
    "combine ",
)
_SYNTHESIS_KEYWORDS = (
    "across",
    "mentioned",
    "priorities",
    "announcements",
    "deadlines",
    "requirements",
    "changes",
    "figures",
)

def _lemmatize(token: str) -> str:
    """Return the base (lemma) form if the token is an irregular verb, else the token itself."""
    return _IRREGULAR_BASE.get(token, token)


def _stem_token(token: str) -> str:
    """Return the Snowball English stem of a token."""
    return _stemmer.stemWord(token)


def _base_tokens(question: str) -> list[str]:
    """Extract filtered, lowered original tokens without expansion."""
    cleaned = _FTS_SPECIAL.sub(" ", question).lower()
    return [t for t in cleaned.split() if len(t) > 2 and t not in _STOPWORDS]


def _normalise_and_expand_tokens(question: str) -> list[str]:
    """Expand tokens with lemmas and Snowball stems for ranking/comparison."""
    base = _base_tokens(question)
    expanded: set[str] = set()
    for token in base:
        expanded.add(token)
        lemma = _lemmatize(token)
        expanded.add(lemma)
        for form in (token, lemma):
            stem = _stem_token(form)
            if stem:
                expanded.add(stem)
    return sorted(expanded)


def _build_fts_query(question: str) -> str:
    """Build an FTS5 query with prefix matching on stemmed forms."""
    base = _base_tokens(question)
    parts: list[str] = []
    seen: set[str] = set()
    for token in base:
        if token not in seen:
            parts.append(token)
            seen.add(token)
        lemma = _lemmatize(token)
        if lemma != token and lemma not in seen:
            parts.append(lemma)
            seen.add(lemma)
        for form in (token, lemma):
            stem = _stem_token(form)
            if stem:
                prefix = stem + "*"
                if prefix not in seen:
                    parts.append(prefix)
                    seen.add(prefix)
    return " OR ".join(parts) if parts else ""


def is_synthesis_question(question: str) -> bool:
    lowered = question.lower()
    if lowered.startswith(_SYNTHESIS_PREFIXES):
        return True
    if any(kw in lowered for kw in _SYNTHESIS_KEYWORDS):
        return True
    if len(_question_terms(question)) >= 8 and (lowered.count(" and ") + lowered.count(",")) >= 2:
        return True
    return False


def _question_terms(question: str) -> list[str]:
    return _normalise_and_expand_tokens(question)


def _question_phrases(question: str) -> list[str]:
    terms = _base_tokens(question)
    phrases: list[str] = []
    for size in (4, 3, 2):
        if len(terms) < size:
            continue
        for index in range(len(terms) - size + 1):
            phrase = " ".join(terms[index:index + size])
            if phrase not in phrases:
                phrases.append(phrase)
    return phrases[:8]


def _extract_literal_clues(text: str) -> list[str]:
    clues: list[str] = []
    for pattern in (_DATE_PHRASE_RE, _QUARTER_RE, _MONEY_RE, _DOT_IDENTIFIER_RE, _ALNUM_PHRASE_RE):
        for match in pattern.findall(text):
            clue = match if isinstance(match, str) else " ".join(part for part in match if part)
            cleaned = " ".join(str(clue).split()).strip()
            if cleaned and cleaned not in clues:
                clues.append(cleaned)
    return clues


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
    fts_query = _build_fts_query(question)
    if not fts_query:
        return []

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


def _expand_date_formats(text: str) -> list[str]:
    """Generate alternative date format strings for any 'Month DD' mentions.

    For 'November 30' produces: ['Nov 30', '11/30'].
    """
    variants: list[str] = []
    for match in _FULL_DATE_RE.finditer(text):
        month_name = match.group(1).lower()
        day = match.group(2)
        abbr, num = _MONTH_NAMES.get(month_name, ("", ""))
        if abbr:
            variants.append(f"{abbr} {day}")
        if num:
            variants.append(f"{num}/{day}")
    return variants


def is_comparison_question(question: str) -> bool:
    """Return True if the question asks to compare or diff two topics."""
    return bool(_COMPARISON_RE.search(question))


def decompose_comparison(question: str) -> list[str]:
    """Extract sub-topic search queries from a comparison question.

    For 'What changed from the customer feedback digest to the formal product
    strategy notes?' returns queries for each side of the comparison.
    """
    match = _COMPARISON_SPLIT_RE.search(question)
    if match:
        return [match.group(1).strip(), match.group(2).strip()]
    return []


def _should_run_literal_search(query: str) -> bool:
    stripped = query.strip()
    if not stripped:
        return False
    return bool(_extract_literal_clues(stripped) or _expand_date_formats(stripped) or len(stripped.split()) <= 4)


def _search_messages_literal(
    conn: sqlite3.Connection,
    query: str,
    top_k: int,
    *,
    query_index: int = 0,
) -> list[dict]:
    if not _should_run_literal_search(query):
        return []

    clues = _extract_literal_clues(query)
    clues.extend(_expand_date_formats(query))
    if not clues:
        normalized = " ".join(query.lower().split())
        clues = [normalized] if normalized else []
    if not clues:
        return []

    results: list[dict] = []
    seen_message_ids: set[str] = set()
    for clue in clues[:5]:
        like_pattern = f"%{' '.join(clue.lower().split())}%"
        rows = conn.execute(
            """SELECT gmail_message_id, gmail_thread_id, subject,
                      sender, recipients, sent_at, body_text
               FROM messages
               WHERE lower(subject) LIKE ? OR lower(body_text) LIKE ?
               ORDER BY sent_at DESC
               LIMIT ?""",
            (like_pattern, like_pattern, top_k),
        ).fetchall()
        for row in rows:
            message_id = row[0]
            if message_id in seen_message_ids:
                continue
            seen_message_ids.add(message_id)
            results.append(
                {
                    "gmail_message_id": message_id,
                    "gmail_thread_id": row[1],
                    "subject": row[2],
                    "sender": row[3],
                    "recipients": row[4],
                    "sent_at": row[5],
                    "body_text": row[6],
                    "_fts_rank": 0.0,
                    "_query_index": query_index,
                }
            )
    return results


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
    # Collect literal clues (dates, dollar amounts, etc.) + date-format variants.
    literal_clues = _extract_literal_clues(question)
    literal_clues.extend(_expand_date_formats(question))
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

        # Boost threads that contain exact literal clues from the question.
        clue_hits = sum(1 for clue in literal_clues if clue.lower() in combined_text.lower())

        thread_hits = hits_by_thread.get(thread_id, [])
        distinct_query_count = len({hit.get("_query_index", 0) for hit in thread_hits})
        hit_count = len(thread_hits)
        first_hit = min((hit.get("_seed_order", 0) for hit in thread_hits), default=0)

        score = (
            (subject_overlap * 12.0)
            + (body_overlap * 4.0)
            + (phrase_hits * 8.0)
            + (clue_hits * 10.0)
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


def _select_thread_ids_for_mode(
    ranked_threads: list[tuple[str, float]],
    *,
    synthesis: bool,
) -> list[str]:
    if not synthesis:
        return _select_thread_ids(ranked_threads)

    # Synthesis mode: always allow multiple threads regardless of dominance
    selected: list[str] = []
    for thread_id, score in ranked_threads:
        if score <= 0:
            continue
        selected.append(thread_id)
        if len(selected) >= MAX_SYNTHESIS_THREADS:
            break
    return selected if selected else _select_thread_ids(ranked_threads)


def _expand_top_threads(
    conn: sqlite3.Connection,
    seed_hits: list[dict],
    *,
    question: str,
    synthesis: bool = False,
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
    selected_threads = _select_thread_ids_for_mode(
        ranked_threads,
        synthesis=synthesis,
    )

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
    synthesis = is_synthesis_question(question)
    top_k = SYNTHESIS_TOP_K if synthesis else INITIAL_TOP_K
    seed_hits = _search_messages(conn, question, top_k=top_k)
    return _expand_top_threads(conn, seed_hits, question=question, synthesis=synthesis)


def search_many(
    conn: sqlite3.Connection,
    queries: list[str],
    *,
    question: str | None = None,
    synthesis: bool = False,
) -> list[dict]:
    """Run first-pass FTS retrieval for multiple lexical queries and merge hits."""
    merged_hits: list[dict] = []
    seen_message_ids: set[str] = set()
    top_k = SYNTHESIS_TOP_K if synthesis else INITIAL_TOP_K

    for query_index, query in enumerate(queries):
        hits = _search_messages(conn, query, top_k=top_k, query_index=query_index)
        hits.extend(
            _search_messages_literal(
                conn,
                query,
                top_k=top_k,
                query_index=query_index,
            )
        )
        for hit in hits:
            message_id = hit["gmail_message_id"]
            if message_id in seen_message_ids:
                continue
            seen_message_ids.add(message_id)
            merged_hits.append(hit)

    ranking_question = question or (queries[0] if queries else "")
    return _expand_top_threads(
        conn,
        merged_hits,
        question=ranking_question,
        synthesis=synthesis,
    )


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
