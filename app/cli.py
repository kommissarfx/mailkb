"""CLI entry point: ingest, ask, and search commands."""

import argparse
import getpass
import logging
import os
import re
import sys
from pathlib import Path

from dotenv import load_dotenv
from prompt_toolkit.application import Application
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import HSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl

from app.db import connect
from app.parse_mbox import parse
from app.ingest import ingest_messages, mailbox_summary
from app.rendering import (
    INSUFFICIENT_EVIDENCE_ANSWER,
    OUT_OF_SCOPE_ANSWER,
    normalize_answer_text,
    render_search_results,
    render_sources,
)
from app.retrieve import (
    decompose_comparison,
    format_evidence,
    has_confident_match,
    is_comparison_question,
    is_synthesis_question,
    search,
    search_many,
)
from app.answer import (
    answer_is_supported,
    generate_answer,
    is_out_of_scope_request,
    rewrite_queries,
    verify_answer_sources,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = str(PROJECT_ROOT / "data" / "mailbox.db")
ENV_FILE_NAME = ".env"
ENV_FILE_PATH = PROJECT_ROOT / ENV_FILE_NAME
MAX_RETRIEVAL_ROUNDS = 2
RETRY_QUERY_LIMIT = 3

logger = logging.getLogger("mailkb")
USE_COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
CAN_USE_INTERACTIVE_MENUS = sys.stdin.isatty() and sys.stdout.isatty()
HELP_SECTIONS = [
    (
        "Command-line mode",
        [
            ("mailkb", "Open the interactive app."),
            ('mailkb ask "question"', "Ask AI about your inbox and get a cited answer."),
            (
                'mailkb search "query"',
                "Browse letters by keyword without calling the model.",
            ),
            ("mailkb help", "Show this help screen."),
        ],
    ),
    (
        "Interactive mode",
        [
            ("Ask", "Ask AI about your inbox and get a cited answer."),
            ("Search", "Browse letters by keyword without calling the model."),
            ("Help", "Show this help screen."),
            ("LLM Provider", "Change provider or update the API key."),
            ("Exit", "Close mailkb."),
        ],
    ),
]
PROVIDER_CHOICES = (
    ("claude", "Claude"),
    ("llmapi", "LLMAPI"),
)


def _style(text: str, code: str) -> str:
    if not USE_COLOR:
        return text
    return f"\033[{code}m{text}\033[0m"


def _heading(text: str) -> str:
    return _style(text, "1;38;2;23;92;211")


def _success(text: str) -> str:
    return _style(text, "1;32")


def _warning(text: str) -> str:
    return _style(text, "1;33")


def _error(text: str) -> str:
    return _style(text, "1;31")


def _muted(text: str) -> str:
    return _style(text, "2")


def _accent(text: str) -> str:
    return _style(text, "1;38;2;23;92;211")


def _neutral_label(text: str) -> str:
    return _style(text, "1;38;2;23;92;211")


def _thinking_label(text: str) -> str:
    return _neutral_label(text)


def _reverse(text: str) -> str:
    return _style(text, "7")


def _strip_ansi(text: str) -> str:
    cleaned = []
    in_escape = False
    for char in text:
        if char == "\033":
            in_escape = True
            continue
        if in_escape:
            if char == "m":
                in_escape = False
            continue
        cleaned.append(char)
    return "".join(cleaned)


def _normalize_provider(provider: str | None) -> str | None:
    normalized = (provider or "").strip().lower()
    if normalized in {choice[0] for choice in PROVIDER_CHOICES}:
        return normalized
    return None


def _get_provider() -> str:
    return _normalize_provider(os.environ.get("LLM_PROVIDER")) or "claude"


def _read_env_config() -> dict[str, str]:
    if not ENV_FILE_PATH.exists():
        return {}

    config: dict[str, str] = {}
    for line in ENV_FILE_PATH.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        config[key.strip()] = value.strip()
    return config


def _provider_from_env_file() -> str | None:
    return _normalize_provider(_read_env_config().get("LLM_PROVIDER"))


def _find_misnamed_env_files() -> list[str]:
    candidates = []
    for path in PROJECT_ROOT.iterdir():
        if not path.is_file():
            continue
        name = path.name
        if name == ENV_FILE_NAME:
            continue
        if "env" in name.lower() and (name.startswith(".") or name.endswith(".env")):
            candidates.append(name)
    return sorted(candidates)


def _require_api_key() -> None:
    misnamed = _find_misnamed_env_files()
    env_provider = _provider_from_env_file()

    if not ENV_FILE_PATH.exists() or env_provider is None:
        print(_error("Error: API key is not configured."), file=sys.stderr)
        print(f"Expected file: {ENV_FILE_PATH}", file=sys.stderr)
        if misnamed:
            print("\nPossible wrong env filename(s) found:", file=sys.stderr)
            for name in misnamed:
                print(f"  - {name}", file=sys.stderr)
            print(f"Rename the correct one to '{ENV_FILE_NAME}'.", file=sys.stderr)
        sys.exit(1)

    provider = env_provider
    if provider == "claude":
        api_key_name = "ANTHROPIC_API_KEY"
        api_key = os.environ.get(api_key_name, "").strip()
        setup_hint = "https://console.anthropic.com/settings/keys"
    elif provider == "llmapi":
        api_key_name = "LLMAPI_API_KEY"
        api_key = os.environ.get(api_key_name, "").strip()
        setup_hint = "https://app.llmapi.ai/api-keys"
    else:
        api_key_name = "ANTHROPIC_API_KEY"
        api_key = os.environ.get(api_key_name, "").strip()
        setup_hint = "https://console.anthropic.com/settings/keys"

    if api_key:
        return

    print(_error(f"Error: {api_key_name} is not configured."), file=sys.stderr)
    print(f"Expected file: {ENV_FILE_PATH}", file=sys.stderr)
    print("Add this line to the file:", file=sys.stderr)
    print(f"  {api_key_name}=your-api-key", file=sys.stderr)
    print(f"Get key: {setup_hint}", file=sys.stderr)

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
        or "incorrect api key" in text
        or "authentication_error" in text
        or "unauthorized" in text
        or "invalid x-api-key" in text
        or "credit balance is too low" in text
    )


def _get_provider_error_details(provider: str | None = None) -> tuple[str, str]:
    provider = _normalize_provider(provider or _get_provider()) or "claude"
    if provider == "claude":
        return ("ANTHROPIC_API_KEY", "https://console.anthropic.com/settings/keys")
    if provider == "llmapi":
        return ("LLMAPI_API_KEY", "https://app.llmapi.ai/api-keys")
    return ("ANTHROPIC_API_KEY", "https://console.anthropic.com/settings/keys")


def _read_env_lines() -> list[str]:
    if not ENV_FILE_PATH.exists():
        return []
    return ENV_FILE_PATH.read_text(encoding="utf-8").splitlines()


def _write_env_lines(lines: list[str]) -> None:
    ENV_FILE_PATH.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def _upsert_env_var(key: str, value: str) -> None:
    lines = _read_env_lines()
    updated: list[str] = []
    found = False

    for line in lines:
        if line.startswith(f"{key}="):
            updated.append(f"{key}={value}")
            found = True
        else:
            updated.append(line)

    if not found:
        updated.append(f"{key}={value}")

    _write_env_lines(updated)
    os.environ[key] = value


def _provider_config(provider: str) -> tuple[str, str, str]:
    if provider == "claude":
        return ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "claude-haiku-4-5")
    if provider == "llmapi":
        return ("LLMAPI_API_KEY", "LLMAPI_MODEL", "gemini-3-flash-preview")
    return ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "claude-haiku-4-5")


def _set_provider(provider: str) -> None:
    key_name, model_name, default_model = _provider_config(provider)
    _upsert_env_var("LLM_PROVIDER", provider)
    _upsert_env_var(model_name, os.environ.get(model_name, "").strip() or default_model)
    print(_success(f"Provider set to {_provider_label(provider)}."))
    print(f"Expected key: {key_name}")


def _prompt_for_secret(label: str) -> str | None:
    try:
        value = getpass.getpass(f"Enter {label}: ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled.")
        return None
    if not value:
        print("No value entered.")
        return None
    return value


def _enter_new_key_for_current_provider() -> bool:
    key_name, _, _ = _provider_config(_get_provider())
    value = _prompt_for_secret(key_name)
    if value:
        _upsert_env_var(key_name, value)
        print(_success(f"Saved {key_name} to {ENV_FILE_PATH}"))
        return True
    return False


def _recover_after_provider_update() -> str:
    return _choose_option(
        "Connection updated",
        "Choose what to do next:",
        [
            ("retry", "Resend the question"),
            ("ask", "Ask new question"),
            ("menu", "Return to menu"),
        ],
        echo_selection=False,
    ) or "menu"


def _recover_from_api_error() -> str:
    while True:
        options = [("new_key", "Enter a new key")]
        current_provider = _get_provider()
        for provider, label in PROVIDER_CHOICES:
            if provider == current_provider:
                continue
            options.append((f"switch_{provider}", f"Switch to {label}"))
        options.append(("menu", "Return to main menu"))

        action = _choose_option(
            "Connection help",
            "Choose how to fix the provider settings:",
            options,
            echo_selection=False,
        )

        if action is None:
            return "menu"
        if action == "menu":
            return "menu"
        if action == "new_key":
            if _enter_new_key_for_current_provider():
                return _recover_after_provider_update()
            continue
        if action.startswith("switch_"):
            provider = action.removeprefix("switch_")
            _set_provider(provider)
            if _enter_new_key_for_current_provider():
                return _recover_after_provider_update()
            continue


def _provider_label(provider: str | None = None) -> str:
    current = _normalize_provider(provider or _get_provider()) or "claude"
    for provider_key, label in PROVIDER_CHOICES:
        if provider_key == current:
            return label
    return "Claude"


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
    synthesis = is_synthesis_question(question)

    # --- Topic decomposition for comparison questions ---
    if is_comparison_question(question):
        subtopics = decompose_comparison(question)
        if subtopics:
            all_hits: list[dict] = []
            seen_ids: set[str] = set()
            for subtopic in subtopics:
                sub_hits = search_many(
                    conn,
                    [subtopic],
                    question=subtopic,
                    synthesis=False,
                )
                for hit in sub_hits:
                    mid = hit["gmail_message_id"]
                    if mid not in seen_ids:
                        seen_ids.add(mid)
                        all_hits.append(hit)
            if all_hits:
                evidence = format_evidence(all_hits)
                return all_hits, evidence

    queries = [question]
    hits = search_many(
        conn,
        queries,
        question=question,
        synthesis=synthesis,
    )
    evidence = format_evidence(hits)

    if hits and (synthesis or has_confident_match(hits)):
        return hits, evidence

    logger.info("retrieval_diagnostic=low_confidence question=%r", question)

    if MAX_RETRIEVAL_ROUNDS < 2:
        return hits, evidence

    try:
        rewrites = rewrite_queries(
            history,
            question,
            max_queries=RETRY_QUERY_LIMIT + 1,
        )
    except Exception:
        rewrites = []

    retry_queries = _merge_queries(
        [query for query in rewrites if query.strip() and query.strip() != question.strip()],
        max_queries=RETRY_QUERY_LIMIT,
    )
    if not retry_queries:
        return hits, evidence

    hits = search_many(
        conn,
        [question, *retry_queries],
        question=question,
        synthesis=synthesis,
    )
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

    print(_success(f"Imported mailbox into {DEFAULT_DB_PATH}"))
    print(f"Messages: {summary['messages']}")
    print(f"Threads: {summary['threads']}")
    print(f"Date range: {summary['min_date']} to {summary['max_date']}")
    print(f"Unique senders: {summary['unique_senders']}")
    print(f"Skipped duplicates: {stats['duplicates']}")
    print(f"Skipped parser artifacts: {parser_stats['parser_artifacts']}")


def _help_rows(*, include_back: bool = False, include_instructions: bool = False) -> list[tuple[str, str, str | None]]:
    rows: list[tuple[str, str, str | None]] = [("title", "Help", None)]
    for section_title, entries in HELP_SECTIONS:
        rows.append(("blank", "", None))
        rows.append(("section", section_title, None))
        for command, description in entries:
            rows.append(("entry", command, description))
    if include_back:
        rows.append(("blank", "", None))
        rows.append(("back", "Back", None))
    if include_instructions:
        rows.append(("blank", "", None))
        rows.append(("instructions", "Use ↑/↓ to move. Press Enter to select.", None))
    return rows


def _render_help_text(*, include_back: bool = False, include_instructions: bool = False) -> str:
    lines: list[str] = []
    for kind, primary, secondary in _help_rows(
        include_back=include_back,
        include_instructions=include_instructions,
    ):
        if kind == "blank":
            lines.append("")
        elif kind in {"title", "section"}:
            lines.append(_heading(primary))
        elif kind == "entry":
            lines.append(f"  {_neutral_label(primary)}{_muted(f' - {secondary}')}")
        elif kind == "back":
            lines.append(_reverse(f"❯ {primary}"))
        elif kind == "instructions":
            lines.append(primary)
    return "\n".join(lines)


def _help_fragments(*, include_back: bool = False, include_instructions: bool = False) -> list[tuple[str, str]]:
    fragments: list[tuple[str, str]] = []
    for kind, primary, secondary in _help_rows(
        include_back=include_back,
        include_instructions=include_instructions,
    ):
        if kind == "blank":
            fragments.append(("", "\n"))
        elif kind in {"title", "section"}:
            fragments.append(("bold fg:#67d7ff", f"{primary}\n"))
        elif kind == "entry":
            fragments.append(("bold fg:#175cd3", f"  {primary}"))
            fragments.append(("fg:#9a9a9a", f" - {secondary}\n"))
        elif kind == "back":
            fragments.append(("reverse", f"❯ {primary}\n"))
        elif kind == "instructions":
            fragments.append(("", primary))

    return fragments


def _option_key(option: tuple[str, ...]) -> str:
    return option[0]


def _option_label(option: tuple[str, ...]) -> str:
    return option[1]


def _option_description(option: tuple[str, ...]) -> str:
    return option[2] if len(option) > 2 else ""


def _choose_option(
    title: str,
    text: str,
    options: list[tuple[str, ...]],
    *,
    echo_selection: bool = True,
) -> str | None:
    if CAN_USE_INTERACTIVE_MENUS:
        return _choose_option_interactive(
            title,
            text,
            options,
            echo_selection=echo_selection,
        )
    return _choose_option_numeric(
        title,
        text,
        options,
        echo_selection=echo_selection,
    )


def _choose_option_numeric(
    title: str,
    text: str,
    options: list[tuple[str, ...]],
    *,
    echo_selection: bool = True,
) -> str | None:
    print()
    print(_heading(title))
    print(_muted(text))
    for index, option in enumerate(options, start=1):
        label = _option_label(option)
        description = _option_description(option)
        print(f"  {_accent(str(index) + '.')} {label}")
        if description:
            print(f"     {_muted(description)}")

    while True:
        try:
            raw = input(f"{_accent('Pick a number: ')}").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye.")
            return None
        if not raw:
            print(_warning("Please enter a number."))
            continue
        if not raw.isdigit():
            print(_warning("Please enter a valid number."))
            continue
        selected = int(raw)
        if 1 <= selected <= len(options):
            selected_option = options[selected - 1]
            selected_key = _option_key(selected_option)
            selected_label = _option_label(selected_option)
            if echo_selection:
                print(_success(f"Selected: {selected_label}"))
            return selected_key
        print(_warning("That option is not available."))


def _choose_option_interactive(
    title: str,
    text: str,
    options: list[tuple[str, ...]],
    *,
    echo_selection: bool = True,
) -> str | None:
    selected_index = 0
    result: str | None = None

    def get_text():
        fragments: list[tuple[str, str]] = [
            ("", _strip_ansi(_heading(title)) + "\n"),
            ("", _strip_ansi(_muted(text)) + "\n\n"),
        ]
        for index, option in enumerate(options):
            label = _option_label(option)
            description = _option_description(option)
            cursor = "❯ " if index == selected_index else "  "
            style = "reverse fg:#175cd3" if index == selected_index else "fg:#175cd3"
            fragments.append((style, f"{cursor}{label}\n"))
            if description:
                fragments.append(("fg:#9a9a9a", f"   {description}\n"))
        fragments.append(("", "\nUse ↑/↓ to move. Press Enter to select."))
        return fragments

    kb = KeyBindings()

    @kb.add("up")
    def _go_up(event):
        nonlocal selected_index
        selected_index = (selected_index - 1) % len(options)

    @kb.add("down")
    def _go_down(event):
        nonlocal selected_index
        selected_index = (selected_index + 1) % len(options)

    @kb.add("enter")
    def _accept(event):
        nonlocal result
        result = options[selected_index][0]
        event.app.exit()

    @kb.add("c-c")
    @kb.add("c-d")
    def _cancel(event):
        event.app.exit()

    root = HSplit(
        [
            Window(
                content=FormattedTextControl(get_text),
                always_hide_cursor=True,
            )
        ]
    )

    app = Application(
        layout=Layout(root),
        key_bindings=kb,
        full_screen=False,
        mouse_support=False,
    )
    app.run()

    if result is None:
        print("\nGoodbye.")
        return None

    selected_label = next(
        _option_label(option)
        for option in options
        if _option_key(option) == result
    )
    if echo_selection:
        print(_success(f"Selected: {selected_label}"))
    return result


def _prompt_for_question() -> str | None:
    print()
    print("Press Enter on an empty question to return to the main menu.")
    print()
    try:
        question = input("Question: ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\nGoodbye.")
        return None
    if not question:
        return "__menu__"
    return question


def _prepare_answer_output(answer_text: str, hits: list[dict]) -> tuple[str, list[int]]:
    cleaned, suppress_sources = normalize_answer_text(answer_text)
    if suppress_sources:
        return cleaned, []

    # Strip any leftover citation markers the model may have included
    cleaned = re.sub(r'\s*\[\d+\]', '', cleaned).strip()
    # All hits passed in are already verified — show them all
    source_numbers = list(range(1, len(hits) + 1)) if hits else []
    return cleaned, source_numbers


def _render_answer_output(
    answer_text: str,
    hits: list[dict],
    *,
    full_letters: bool = False,
) -> tuple[str, list[int]]:
    cleaned, source_numbers = _prepare_answer_output(answer_text, hits)
    parts = [
        _heading("Results"),
        cleaned,
    ]
    compact_sources = render_sources(hits, source_numbers, full_letters=full_letters)
    if compact_sources:
        parts.extend(["", _neutral_label("Sources"), compact_sources])
    return "\n".join(parts).strip(), source_numbers


def _clear_screen() -> None:
    if CAN_USE_INTERACTIVE_MENUS:
        print("\033[2J\033[H", end="")


def _print_answer_view(
    answer_text: str,
    hits: list[dict],
    *,
    full_letters: bool = False,
    refresh: bool = False,
) -> list[int]:
    if refresh:
        _clear_screen()
    rendered_output, source_numbers = _render_answer_output(
        answer_text,
        hits,
        full_letters=full_letters,
    )
    print()
    print(rendered_output)
    print()
    return source_numbers


def _answer_question(conn, question: str) -> tuple[list[dict], str] | None:
    print()
    print(_thinking_label("Thinking..."), flush=True)

    if is_out_of_scope_request(question):
        logger.info("retrieval_diagnostic=model_refusal question=%r", question)
        return [], OUT_OF_SCOPE_ANSWER

    hits, evidence = _retrieve_evidence(conn, question)
    if not hits:
        logger.info("retrieval_diagnostic=no_hits question=%r", question)
        return [], "I cannot answer this based on the provided email evidence."

    try:
        answer = generate_answer(question, evidence)
    except Exception as e:
        if _is_invalid_api_key_error(e):
            api_key_name, setup_hint = _get_provider_error_details()
            print(f"\n{_error(f'Error: {api_key_name} is invalid.')}")
            print(f"File: {ENV_FILE_PATH}")
            print(f"Get key: {setup_hint}")
        else:
            print(f"\n{_error('Error calling the model provider.')}")
            print(f"Details: {e}")
        raise

    if not answer or not answer.strip():
        print(_warning("The model returned an empty answer.\n"))
        print(_heading("Retrieved sources:"))
        print(evidence)
        return None

    try:
        if not answer_is_supported(question, answer, evidence):
            logger.info("retrieval_diagnostic=validator_reject question=%r", question)
            answer = INSUFFICIENT_EVIDENCE_ANSWER
            return [], answer
    except Exception:
        pass

    # Use the retrieved hit set as displayable evidence to avoid under-citation.
    verified_hits = hits

    if verified_hits:
        verified_evidence = format_evidence(verified_hits)
        try:
            if not answer_is_supported(question, answer, verified_evidence):
                regenerated_answer = generate_answer(question, verified_evidence)
                if regenerated_answer and answer_is_supported(question, regenerated_answer, verified_evidence):
                    answer = regenerated_answer
                else:
                    answer = INSUFFICIENT_EVIDENCE_ANSWER
                    verified_hits = []
        except Exception:
            pass

    # Filter display hits to only those the model actually used.
    if verified_hits:
        try:
            used_indices = verify_answer_sources(
                question, answer, format_evidence(verified_hits), len(verified_hits)
            )
            verified_hits = [verified_hits[i - 1] for i in used_indices if 1 <= i <= len(verified_hits)]
        except Exception:
            pass

    return verified_hits, answer


def _prompt_for_search_query() -> str | None:
    print()
    print("Press Enter on an empty query to return to the main menu.")
    print()
    try:
        query = input(_accent("Search query: ")).strip()
    except (EOFError, KeyboardInterrupt):
        print("\nGoodbye.")
        return None
    if not query:
        return "__menu__"
    return query


def _run_help_flow() -> str | None:
    if CAN_USE_INTERACTIVE_MENUS:
        return _run_help_flow_interactive()
    return _run_help_flow_numeric()


def _run_help_flow_numeric() -> str | None:
    print()
    print(_render_help_text())
    print()
    print(f"  {_accent('1.')} Back")

    while True:
        try:
            raw = input(f"{_accent('Pick a number: ')}").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye.")
            return None
        if raw == "1":
            return "back"
        print(_warning("Please enter 1 to go back."))


def _run_help_flow_interactive() -> str | None:
    result: str | None = None

    def get_text():
        return _help_fragments(include_back=True, include_instructions=True)

    kb = KeyBindings()

    @kb.add("up")
    @kb.add("down")
    def _noop(_event):
        return

    @kb.add("enter")
    def _accept(event):
        nonlocal result
        result = "back"
        event.app.exit()

    @kb.add("c-c")
    @kb.add("c-d")
    def _cancel(event):
        event.app.exit()

    root = HSplit(
        [
            Window(
                content=FormattedTextControl(get_text),
                always_hide_cursor=True,
            )
        ]
    )

    app = Application(
        layout=Layout(root),
        key_bindings=kb,
        full_screen=False,
        mouse_support=False,
    )
    app.run()

    if result is None:
        print("\nGoodbye.")
        return None
    return result


def _run_search_flow(conn) -> None:
    while True:
        query = _prompt_for_search_query()
        if query is None:
            return
        if query == "__menu__":
            return

        hits = search(conn, query)
        if not hits:
            print()
            print(_warning("No relevant messages found."))
            print()
        else:
            print()
            print(_heading("Results"))
            print(render_search_results(hits))
            print()

        while True:
            action = _choose_option(
                "Search",
                "Choose what to do next:",
                [
                    ("search", "Run a new search"),
                    ("menu", "Return to menu"),
                ],
                echo_selection=False,
            )
            if action is None:
                return
            if action == "search":
                break
            if action == "menu":
                return


def _run_settings_flow() -> str:
    while True:
        current_provider = _normalize_provider(_get_provider()) or "claude"
        provider = _provider_label()
        options: list[tuple[str, str]] = [("key", "Change API key")]
        for provider_key, label in PROVIDER_CHOICES:
            if provider_key == current_provider:
                continue
            options.append((provider_key, f"Switch to {label}"))
        options.append(("back", "Back"))

        action = _choose_option(
            "LLM Provider",
            f"Current provider: {provider}",
            options,
            echo_selection=False,
        )

        if action is None:
            return "back"
        if action == "back":
            return "back"
        if action == "key":
            _, setup_hint = _get_provider_error_details(current_provider)
            print(f"Get your key: {setup_hint}")
            _enter_new_key_for_current_provider()
            continue
        if action in {choice[0] for choice in PROVIDER_CHOICES}:
            _set_provider(action)
            _, setup_hint = _get_provider_error_details(action)
            print(f"Get your key: {setup_hint}")
            _enter_new_key_for_current_provider()
            continue


def _run_question_flow(conn) -> None:
    while True:
        question = _prompt_for_question()
        if question is None:
            return
        if question == "__menu__":
            return

        _require_api_key()

        while True:
            try:
                result = _answer_question(conn, question)
            except Exception:
                recovery = _recover_from_api_error()
                if recovery == "menu":
                    return
                if recovery == "ask":
                    result = None
                    break
                if recovery == "retry":
                    continue
                return
            break

        if result is None:
            continue
        hits, answer_text = result
        source_numbers = _print_answer_view(answer_text, hits, full_letters=False)
        letters_expanded = False

        while True:
            options = [
                ("ask", "Ask new question"),
            ]
            if not letters_expanded:
                options.append(("letters", "Show full letters"))
            options.extend(
                [
                    ("menu", "Return to menu"),
                ]
            )
            action = _choose_option(
                "Next step",
                "Choose what to do next:",
                options,
                echo_selection=False,
            )

            if action is None:
                return
            if action == "ask":
                break
            if action == "letters":
                if source_numbers and not letters_expanded:
                    source_numbers = _print_answer_view(
                        answer_text,
                        hits,
                        full_letters=True,
                        refresh=True,
                    )
                    letters_expanded = True
                continue
            if action == "menu":
                return


def _interactive_app() -> None:
    if not os.path.isfile(DEFAULT_DB_PATH):
        print(
            f"Error: database not found at {DEFAULT_DB_PATH}\n"
            "Run ingest first:\n"
            '  mailkb ingest "<path-to-mbox>"',
            file=sys.stderr,
        )
        sys.exit(1)

    conn = connect(DEFAULT_DB_PATH)

    print()
    print(_heading("mailkb"))
    print(
        _muted(
            "AI-powered inbox knowledge base.\n"
            "Ask a question about your emails in natural language and receive an accurate, cited answer."
        )
    )
    print()

    try:
        while True:
            action = _choose_option(
                "mailkb",
                "Choose an action:",
                [
                    ("ask", "Ask"),
                    ("search", "Search"),
                    ("help", "Help"),
                    ("provider", "LLM Provider"),
                    ("exit", "Exit"),
                ],
            )

            if action in (None, "exit"):
                print("Goodbye.")
                return
            if action == "help":
                help_action = _run_help_flow()
                if help_action is None:
                    return
                continue
            if action == "provider":
                _run_settings_flow()
                continue
            if action == "ask":
                _run_question_flow(conn)
                continue
            if action == "search":
                _run_search_flow(conn)
    finally:
        conn.close()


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
    try:
        try:
            result = _answer_question(conn, args.question)
        except Exception:
            sys.exit(1)
    finally:
        conn.close()

    if result is None:
        sys.exit(1)
    hits, answer_text = result
    _print_answer_view(answer_text, hits, full_letters=False)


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
    print(render_search_results(hits))


def cmd_help(_args):
    """Print command and interactive help."""
    print()
    print(_render_help_text())
    print()


def main():
    load_dotenv(dotenv_path=ENV_FILE_PATH)

    parser = argparse.ArgumentParser(
        prog="mailkb",
        description="Gmail .mbox AI Q&A Knowledge Base",
    )
    sub = parser.add_subparsers(dest="command")

    # --- ingest ---
    p_ingest = sub.add_parser("ingest", help=argparse.SUPPRESS)
    p_ingest.add_argument("mbox_path", help="Path to .mbox file")

    # --- ask ---
    p_ask = sub.add_parser("ask", help="Ask a single question about the email archive")
    p_ask.add_argument("question", help="Natural-language question")

    # --- search ---
    p_search = sub.add_parser("search", help="Inspect retrieved evidence without LLM generation")
    p_search.add_argument("query", help="Search query")

    # --- help ---
    sub.add_parser("help", help="Show CLI and interactive help")

    args = parser.parse_args()

    if not args.command:
        _interactive_app()
    elif args.command == "ingest":
        cmd_ingest(args)
    elif args.command == "ask":
        cmd_ask(args)
    elif args.command == "search":
        cmd_search(args)
    elif args.command == "help":
        cmd_help(args)


if __name__ == "__main__":
    main()
