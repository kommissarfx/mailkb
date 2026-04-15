"""Helpers for consistent CLI rendering of answers and sources."""

from __future__ import annotations

import re
from datetime import datetime

_CITATION_RE = re.compile(r"\[(\d+)\]")
_HEADING_RE = re.compile(r"^\s*(Answer|Sources)\s*:\s*$", re.IGNORECASE | re.MULTILINE)
_SOURCE_BLOCK_RE = re.compile(r"\n\s*Sources\s*:\s*.*$", re.IGNORECASE | re.DOTALL)
_SENTENCE_END_RE = re.compile(r'[.!?]["\')\]]*(?=\s|$)')
INSUFFICIENT_EVIDENCE_ANSWER = "I cannot answer this based on the provided email evidence."
OUT_OF_SCOPE_ANSWER = (
    "This request is outside the email knowledge base, so I cannot answer it from the provided email evidence."
)


def format_display_datetime(raw_value: str) -> str:
    """Render timestamps as YYYY-MM-DD HH:MM when they look ISO-like."""
    if not raw_value:
        return ""

    candidate = raw_value.strip()
    normalized = candidate.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return candidate
    return parsed.strftime("%Y-%m-%d %H:%M")


def clean_answer_text(text: str) -> str:
    """Remove markdown emphasis and model-added answer/source wrappers."""
    cleaned = text.strip()
    cleaned = cleaned.replace("**", "").replace("__", "").replace("`", "")
    cleaned = _SOURCE_BLOCK_RE.sub("", cleaned).strip()
    cleaned = _HEADING_RE.sub("", cleaned).strip()
    cleaned = _trim_incomplete_trailing_sentence(cleaned)
    return cleaned


def _trim_incomplete_trailing_sentence(text: str) -> str:
    """Drop a dangling partial sentence left behind after stripping provider source blocks."""
    if not text:
        return text

    if _SENTENCE_END_RE.search(text[-4:]):
        return text

    sentence_endings = list(_SENTENCE_END_RE.finditer(text))
    if not sentence_endings:
        return text

    return text[:sentence_endings[-1].end()].rstrip()


def normalize_answer_text(text: str) -> tuple[str, bool]:
    """Collapse provider refusals into a small set of source-free responses."""
    cleaned = clean_answer_text(text)
    lowered = cleaned.lower()

    if (
        "outside the email knowledge base" in lowered
        or "not a question about the corporate email knowledge base" in lowered
        or "not related to the email knowledge base" in lowered
        or "not about the email knowledge base" in lowered
    ):
        return OUT_OF_SCOPE_ANSWER, True

    if INSUFFICIENT_EVIDENCE_ANSWER.lower() in lowered:
        return INSUFFICIENT_EVIDENCE_ANSWER, True

    return cleaned, False


def dedupe_inline_citations(text: str) -> str:
    """Keep the first occurrence of each citation label in the answer text."""
    seen: set[str] = set()

    def _replace(match: re.Match[str]) -> str:
        label = match.group(1)
        if label in seen:
            return ""
        seen.add(label)
        return f"[{label}]"

    deduped = _CITATION_RE.sub(_replace, text)
    deduped = re.sub(r"\s{2,}", " ", deduped)
    deduped = re.sub(r"\s+([,.;:])", r"\1", deduped)
    return deduped.strip()


def extract_used_source_numbers(answer_text: str, hit_count: int) -> list[int]:
    """Return cited source numbers in first-appearance order."""
    ordered: list[int] = []
    for match in _CITATION_RE.finditer(answer_text):
        index = int(match.group(1))
        if index < 1 or index > hit_count or index in ordered:
            continue
        ordered.append(index)
    return ordered


def ensure_at_least_one_citation(answer_text: str, hit_count: int) -> tuple[str, list[int]]:
    """Fallback to [1] when the model returns an answer without citations."""
    used = extract_used_source_numbers(answer_text, hit_count)
    if used or hit_count == 0:
        return answer_text, used
    return f"{answer_text.rstrip()} [1]", [1]


def renumber_citations(answer_text: str, source_numbers: list[int]) -> tuple[str, list[int]]:
    """Renumber cited sources to a compact sequence in first-appearance order."""
    if not source_numbers:
        return answer_text, source_numbers

    mapping = {original: index for index, original in enumerate(source_numbers, start=1)}

    def _replace(match: re.Match[str]) -> str:
        original = int(match.group(1))
        new_number = mapping.get(original)
        if new_number is None:
            return match.group(0)
        return f"[{new_number}]"

    return _CITATION_RE.sub(_replace, answer_text), list(range(1, len(source_numbers) + 1))


def render_sources(hits: list[dict], source_numbers: list[int], *, full_letters: bool = False) -> str:
    """Render either compact source cards or full email bodies."""
    if not hits or not source_numbers:
        return ""

    parts: list[str] = []
    for display_number, hit_index in enumerate(source_numbers, start=1):
        hit = hits[hit_index - 1]
        lines = [
            f"[{display_number}] {hit['subject']}",
            f"from: {hit['sender']}",
            f"to: {hit['recipients']}",
            f"date: {format_display_datetime(hit['sent_at'])}",
        ]
        if full_letters:
            lines.extend(
                [
                    "",
                    hit["body_text"].strip(),
                ]
            )
        parts.append("\n".join(lines).strip())
    separator = "\n" + ("-" * 72) + "\n"
    return separator.join(parts)


def render_search_results(hits: list[dict]) -> str:
    """Render lightweight search results without answer-mode citation wording."""
    if not hits:
        return ""

    parts: list[str] = []
    for i, hit in enumerate(hits, start=1):
        lines = [
            f"[{i}]",
            f"subject: {hit['subject']}",
            f"from: {hit['sender']}",
            f"to: {hit['recipients']}",
            f"date: {format_display_datetime(hit['sent_at'])}",
            "",
            hit["body_text"].strip(),
        ]
        parts.append("\n".join(lines).strip())

    separator = "\n" + ("-" * 72) + "\n"
    return separator.join(parts)
