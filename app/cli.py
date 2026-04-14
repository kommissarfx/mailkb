"""CLI entry point: ingest, ask, chat, and search commands."""

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from app.db import connect
from app.parse_mbox import parse
from app.ingest import ingest_messages, mailbox_summary
from app.retrieve import search, search_many, format_evidence
from app.answer import (
    assess_relevance_and_plan_queries,
    generate_answer,
    rewrite_queries,
    verify_relevant_threads,
)

DEFAULT_DB_PATH = "data/mailbox.db"
ENV_FILE_NAME = ".env"
MAX_RETRIEVAL_ROUNDS = 3
INITIAL_QUERY_LIMIT = 5
RETRY_QUERY_LIMIT = 3


def _get_provider() -> str:
    return os.environ.get("LLM_PROVIDER", "gemini").strip().lower()


def _find_misnamed_env_files() -> list[str]:
    cwd = Path.cwd()
    candidates = []
    for path in cwd.iterdir():
        if not path.is_file():
            continue
        name = path.name
        if name == ENV_FILE_NAME:
            continue
        if "env" in name.lower() and (name.startswith(".") or name.endswith(".env")):
            candidates.append(name)
    return sorted(candidates)


def _require_api_key() -> None:
    provider = _get_provider()
    if provider == "claude":
        api_key_name = "ANTHROPIC_API_KEY"
        api_key = os.environ.get(api_key_name, "").strip()
        setup_hint = "https://console.anthropic.com/settings/keys"
    else:
        api_key_name = "GEMINI_API_KEY"
        api_key = os.environ.get(api_key_name, "").strip()
        setup_hint = "https://aistudio.google.com/apikey"

    if api_key:
        return

    env_path = Path.cwd() / ENV_FILE_NAME
    print(f"Error: {api_key_name} is not configured.", file=sys.stderr)
    print(f"Expected file: {env_path}", file=sys.stderr)
    print("Add this line to the file:", file=sys.stderr)
    print(f"  {api_key_name}=your-api-key", file=sys.stderr)
    print(f"Get key: {setup_hint}", file=sys.stderr)

    misnamed = _find_misnamed_env_files()
    if misnamed:
        print("\nPossible wrong env filename(s) found:", file=sys.stderr)
        for name in misnamed:
            print(f"  - {name}", file=sys.stderr)
        print(f"Rename the correct one to '{ENV_FILE_NAME}'.", file=sys.stderr)

    sys.exit(1)


def _is_invalid_api_key_error(error: Exception) -> bool:
    text = str(error).lower()
    return (
        "api key not valid" in text
        or "invalid api key" in text
        or "authentication_error" in text
        or "invalid x-api-key" in text
        or "credit balance is too low" in text
    )


def _get_provider_error_details() -> tuple[str, str]:
    provider = _get_provider()
    if provider == "claude":
        return ("ANTHROPIC_API_KEY", "https://console.anthropic.com/settings/keys")
    return ("GEMINI_API_KEY", "https://aistudio.google.com/apikey")


def _merge_hits(existing_hits: list[dict], new_hits: list[dict]) -> list[dict]:
    merged: list[dict] = []
    seen_message_ids: set[str] = set()

    for hit in [*existing_hits, *new_hits]:
        message_id = hit["gmail_message_id"]
        if message_id in seen_message_ids:
            continue
        seen_message_ids.add(message_id)
        merged.append(hit)

    return merged


def _merge_queries(*query_groups: list[str], max_queries: int = 6) -> list[str]:
    merged: list[str] = []
    for group in query_groups:
        for query in group:
            cleaned = query.strip()
            if not cleaned or cleaned in merged:
                continue
            merged.append(cleaned)
            if len(merged) >= max_queries:
                return merged
    return merged


def _retrieve_evidence(
    conn,
    question: str,
    history: list[dict] | None = None,
) -> tuple[list[dict], str]:
    attempted_queries: list[str] = []
    unchanged_rounds = 0

    try:
        pending_queries = rewrite_queries(history, question, max_queries=INITIAL_QUERY_LIMIT)
    except Exception:
        pending_queries = [question]

    pending_queries = _merge_queries(pending_queries, max_queries=INITIAL_QUERY_LIMIT)
    if not pending_queries:
        pending_queries = [question]

    hits: list[dict] = []
    evidence = ""

    for _ in range(MAX_RETRIEVAL_ROUNDS):
        queries_to_run = _merge_queries(
            [query for query in pending_queries if query not in attempted_queries],
            max_queries=INITIAL_QUERY_LIMIT,
        )
        if not queries_to_run:
            break

        attempted_queries.extend(queries_to_run)
        new_hits = search_many(conn, queries_to_run)
        merged_hits = _merge_hits(hits, new_hits)
        if len(merged_hits) == len(hits):
            unchanged_rounds += 1
        else:
            unchanged_rounds = 0

        hits = merged_hits
        evidence = format_evidence(hits)

        try:
            is_relevant, refined_queries = assess_relevance_and_plan_queries(
                question=question,
                evidence=evidence,
                attempted_queries=attempted_queries,
                max_queries=RETRY_QUERY_LIMIT,
            )
        except Exception:
            break

        if is_relevant:
            break

        pending_queries = _merge_queries(refined_queries, max_queries=RETRY_QUERY_LIMIT)
        if not pending_queries:
            break

        if unchanged_rounds >= 2:
            break

    if hits:
        try:
            hits = verify_relevant_threads(question, hits, max_threads=2)
            evidence = format_evidence(hits)
        except Exception:
            evidence = format_evidence(hits)

    return hits, evidence


def cmd_ingest(args):
    """Parse an .mbox file and load it into the database."""
    if not os.path.isfile(args.mbox_path):
        print(f"Error: mbox file not found: {args.mbox_path}", file=sys.stderr)
        sys.exit(1)

    messages, parser_stats = parse(args.mbox_path)

    conn = connect(DEFAULT_DB_PATH)
    stats = ingest_messages(conn, messages)
    summary = mailbox_summary(conn)
    conn.close()

    print(f"Imported mailbox into {DEFAULT_DB_PATH}")
    print(f"Messages: {summary['messages']}")
    print(f"Threads: {summary['threads']}")
    print(f"Date range: {summary['min_date']} to {summary['max_date']}")
    print(f"Unique senders: {summary['unique_senders']}")
    print(f"Skipped duplicates: {stats['duplicates']}")
    print(f"Skipped parser artifacts: {parser_stats['parser_artifacts']}")


def cmd_ask(args):
    """Answer a question using the ingested email archive."""
    if not os.path.isfile(DEFAULT_DB_PATH):
        print(
            f"Error: database not found at {DEFAULT_DB_PATH}\n"
            "Run ingest first:\n"
            '  mailkb ingest "<path-to-mbox>"',
            file=sys.stderr,
        )
        sys.exit(1)

    _require_api_key()

    conn = connect(DEFAULT_DB_PATH)
    hits, evidence = _retrieve_evidence(conn, args.question)
    conn.close()

    if not hits:
        print("No relevant messages found for your question.")
        sys.exit(0)

    try:
        answer = generate_answer(args.question, evidence)
    except Exception as e:
        if _is_invalid_api_key_error(e):
            api_key_name, setup_hint = _get_provider_error_details()
            print(f"Error: {api_key_name} is invalid.", file=sys.stderr)
            print(f"Update {Path.cwd() / ENV_FILE_NAME} with a valid key.", file=sys.stderr)
            print(f"Get key: {setup_hint}", file=sys.stderr)
        else:
            print("Error calling Gemini API.", file=sys.stderr)
            print(f"Details: {e}", file=sys.stderr)
            print("\nRetrieved sources (answer generation failed):\n")
            print(evidence)
        sys.exit(1)

    if not answer or not answer.strip():
        print("The model returned an empty answer.\n")
        print("Retrieved sources:\n")
        print(evidence)
        sys.exit(0)

    print(answer)


def cmd_chat(args):
    """Interactive multi-turn Q&A session with conversation memory."""
    if not os.path.isfile(DEFAULT_DB_PATH):
        print(
            f"Error: database not found at {DEFAULT_DB_PATH}\n"
            "Run ingest first:\n"
            '  mailkb ingest "<path-to-mbox>"',
            file=sys.stderr,
        )
        sys.exit(1)

    _require_api_key()

    conn = connect(DEFAULT_DB_PATH)
    history: list[dict] = []  # {"role": "user"|"assistant", "text": str}

    print("Interactive email Q&A (type 'quit' or 'exit' to stop)\n")

    while True:
        try:
            question = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            break

        if not question:
            continue
        if question.lower() in ("quit", "exit", "q"):
            print("Goodbye!")
            break

        hits, evidence = _retrieve_evidence(conn, question, history=history)

        if not hits:
            print("\nNo relevant messages found.\n")
            continue

        try:
            answer = generate_answer(question, evidence, history=history)
        except Exception as e:
            if _is_invalid_api_key_error(e):
                api_key_name, setup_hint = _get_provider_error_details()
                print(f"Error: {api_key_name} is invalid.", file=sys.stderr)
                print(f"Update {Path.cwd() / ENV_FILE_NAME} with a valid key.", file=sys.stderr)
                print(f"Get key: {setup_hint}\n", file=sys.stderr)
                break
            else:
                print(f"Error calling Gemini API: {e}\n", file=sys.stderr)
            continue

        if not answer or not answer.strip():
            print("The model returned an empty answer.\n")
            continue

        print(f"Assistant: {answer}\n")

        # Append this exchange to history for future turns
        history.append({"role": "user", "text": question})
        history.append({"role": "assistant", "text": answer})

    conn.close()


def cmd_search(args):
    """Inspect retrieved evidence without model generation."""
    if not os.path.isfile(DEFAULT_DB_PATH):
        print(
            f"Error: database not found at {DEFAULT_DB_PATH}\n"
            "Run ingest first:\n"
            '  mailkb ingest "<path-to-mbox>"',
            file=sys.stderr,
        )
        sys.exit(1)

    conn = connect(DEFAULT_DB_PATH)
    hits = search(conn, args.query)
    conn.close()

    if not hits:
        print("No relevant messages found.")
        sys.exit(0)

    print(f"Retrieved {len(hits)} messages across top matching threads:\n")
    print(format_evidence(hits))


def main():
    load_dotenv(dotenv_path=ENV_FILE_NAME)

    parser = argparse.ArgumentParser(
        prog="mailkb",
        description="Gmail .mbox AI Q&A Knowledge Base",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # --- ingest ---
    p_ingest = sub.add_parser("ingest", help="Parse and load an .mbox file")
    p_ingest.add_argument("mbox_path", help="Path to .mbox file")

    # --- ask ---
    p_ask = sub.add_parser("ask", help="Ask a single question about the email archive")
    p_ask.add_argument("question", help="Natural-language question")

    # --- chat ---
    p_chat = sub.add_parser("chat", help="Interactive multi-turn Q&A session")

    # --- search ---
    p_search = sub.add_parser("search", help="Inspect retrieved evidence without LLM generation")
    p_search.add_argument("query", help="Search query")

    args = parser.parse_args()

    if args.command == "ingest":
        cmd_ingest(args)
    elif args.command == "ask":
        cmd_ask(args)
    elif args.command == "chat":
        cmd_chat(args)
    elif args.command == "search":
        cmd_search(args)


if __name__ == "__main__":
    main()
