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
from app.answer import generate_answer, rewrite_queries

DEFAULT_DB_PATH = "data/mailbox.db"
ENV_FILE_NAME = ".env"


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
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if api_key:
        return

    env_path = Path.cwd() / ENV_FILE_NAME
    print("Error: GEMINI_API_KEY is not configured.", file=sys.stderr)
    print(f"Expected file: {env_path}", file=sys.stderr)
    print("Add this line to the file:", file=sys.stderr)
    print("  GEMINI_API_KEY=your-api-key", file=sys.stderr)
    print("Get key: https://aistudio.google.com/apikey", file=sys.stderr)

    misnamed = _find_misnamed_env_files()
    if misnamed:
        print("\nPossible wrong env filename(s) found:", file=sys.stderr)
        for name in misnamed:
            print(f"  - {name}", file=sys.stderr)
        print(f"Rename the correct one to '{ENV_FILE_NAME}'.", file=sys.stderr)

    sys.exit(1)


def _is_invalid_api_key_error(error: Exception) -> bool:
    text = str(error).lower()
    return "api key not valid" in text or "invalid api key" in text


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

    try:
        retrieval_queries = rewrite_queries([], args.question, max_queries=3)
        print(f"Using retrieval queries: {', '.join(retrieval_queries)}")
    except Exception:
        retrieval_queries = [args.question]

    conn = connect(DEFAULT_DB_PATH)
    hits = search_many(conn, retrieval_queries)
    conn.close()

    if not hits:
        print("No relevant messages found for your question.")
        sys.exit(0)

    evidence = format_evidence(hits)

    print(f"Found {len(hits)} relevant messages after thread expansion. Generating answer...\n")

    try:
        answer = generate_answer(args.question, evidence)
    except Exception as e:
        if _is_invalid_api_key_error(e):
            print("Error: GEMINI_API_KEY is invalid.", file=sys.stderr)
            print(f"Update {Path.cwd() / ENV_FILE_NAME} with a valid key.", file=sys.stderr)
            print("Get key: https://aistudio.google.com/apikey", file=sys.stderr)
        else:
            print(f"Error calling Gemini API: {e}", file=sys.stderr)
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

        # Rewrite user questions into multiple lexical retrieval queries.
        try:
            retrieval_queries = rewrite_queries(history, question, max_queries=3)
            print(f"  [search: {', '.join(retrieval_queries)}]")
        except Exception:
            retrieval_queries = [question]

        hits = search_many(conn, retrieval_queries)

        if not hits:
            print("\nNo relevant messages found.\n")
            continue

        evidence = format_evidence(hits)
        print(f"  [{len(hits)} messages found, generating answer...]\n")

        try:
            answer = generate_answer(question, evidence, history=history)
        except Exception as e:
            if _is_invalid_api_key_error(e):
                print("Error: GEMINI_API_KEY is invalid.", file=sys.stderr)
                print(f"Update {Path.cwd() / ENV_FILE_NAME} with a valid key.", file=sys.stderr)
                print("Get key: https://aistudio.google.com/apikey\n", file=sys.stderr)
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
