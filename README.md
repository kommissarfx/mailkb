# Gmail .mbox AI Q&A Knowledge Base

A local CLI tool that ingests a Gmail Takeout `.mbox` export, indexes it with SQLite FTS5, and answers natural-language questions with source citations using Gemini or Claude.

## Quick Start

```bash
# 1) Clone and set up (installs dependencies + ingests mailbox)
git clone https://github.com/kommissarfx/mailkb.git
cd mailkb
bash setup.sh

# 2) During setup, choose provider (Claude/Gemini) and paste the matching API key when prompted
# setup.sh writes values directly to .env for you

# 3) Open a new terminal and launch the app
mailkb
```

After setup, `mailkb` should work without manually activating `.venv`. If your terminal cannot find `mailkb`, `setup.sh` prints the exact `PATH` line to add to `~/.zshrc`.

## Public Commands

The CLI is intentionally minimal and tuned for this assignment mailbox.

### 1) `mailkb`

```bash
mailkb
```

Opens the interactive app with arrow-key menus:

- Ask
- Search
- Help
- LLM Provider
- Exit

The welcome screen describes the app as:

> AI-powered inbox knowledge base. Ask a question about your emails in natural language and receive an accurate, cited answer.

In `Ask`, press Enter on an empty question to return to the main menu.

After each answer, the app lets you:

- Ask a new question
- Show full letters
- Return to menu

The `Search` screen is a read-only evidence browser. It shows a `Results` heading, then the matching emails without calling the model. From there you can run a new search or return to the menu.

`Help` is an interactive command list with short descriptions, styled like the main command picker.

`LLM Provider` is available directly from the main menu, where you can:

- replace the current provider API key
- switch between Claude and Gemini
- persist the changes into `.env`

### 2) `ingest`

```bash
mailkb ingest "<path-to-mbox>"
```

Parses `.mbox`, skips parser artifacts, upserts records into `data/mailbox.db`, rebuilds FTS5, and prints an import summary:

```text
Imported mailbox into data/mailbox.db
Messages: 103
Threads: 50
Date range: 2025-09-01 to 2025-11-30
Unique senders: 16
Skipped duplicates: 0
Skipped parser artifacts: 2
```

### 3) `ask`

```bash
mailkb ask "<question>"
```

Non-interactive single-question mode. Useful for quick checks or screenshots.

### 4) `search`

```bash
mailkb search "<query>"
```

Evidence-inspection command. Shows retrieved email evidence without calling the model.

### 5) `help`

```bash
mailkb help
```

Prints the command-line and interactive-mode reference.

`ingest` is intentionally not part of the normal user workflow. The bundled mailbox is imported during `setup.sh`, so after installation the expected interface is just:

- `mailkb`
- `mailkb ask "..."`
- `mailkb search "..."`
- `mailkb help`

## Retrieval Policy

Answer generation uses an iterative lexical retrieval loop tuned for natural-language questions:

1. Plan multiple wording variants from the question (entity wording, business wording, subject-line wording, event/date wording)
2. Run FTS retrieval for that query set
3. Ask the model for an implicit judgment: `RELEVANT` or `NOT_RELEVANT`
4. If `NOT_RELEVANT`, generate a new wording set and retry (up to 3 rounds)
5. Expand to top matching threads and verify the best candidate threads before final answer synthesis
6. Send only the verified evidence bundle to the answer model

This keeps retrieval flexible without hardcoded synonym lists and improves robustness when users phrase the same intent differently.

## Data Model Notes

`messages` preserves both legacy and richer metadata fields:

- Existing: `sender`, `recipients`, `subject`, `sent_at`, `body_text`, `gmail_message_id`, `gmail_thread_id`
- Added: `sender_name`, `sender_email`, `to_recipients`, `cc_recipients`, `in_reply_to`, `references_header`

These fields support cleaner citations and stronger thread-relationship context without changing the core architecture.

## Design Choices (short)

- **SQLite + FTS5**: best fit for a small mailbox corpus; no external infrastructure.
- **Interactive CLI over web UI**: keeps focus on retrieval quality while making the app easier to launch and use live.
- **Arrow-key terminal menus**: implemented with `prompt_toolkit` for a cleaner interactive flow without building a full TUI framework.
- **Model provider**: supports Gemini and Claude; default `.env.example` is set to Claude Haiku 4.5.
- **Parser artifact handling**: skips malformed `.mbox` records caused by stray `From ` boundaries.
- **Local source rendering**: the app renders compact source cards itself, formats dates as `YYYY-MM-DD HH:MM`, and reveals full letters only on demand.

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `LLM_PROVIDER` | No | `claude` or `gemini` (defaults to `gemini` if unset) |
| `ANTHROPIC_API_KEY` | Yes for Claude | API key from Anthropic Console |
| `ANTHROPIC_MODEL` | No | Claude model alias or snapshot (`claude-haiku-4-5` by default) |
| `GEMINI_API_KEY` | Yes for Gemini | API key from Google AI Studio |
| `GEMINI_MODEL` | No | Gemini model name (optional override) |

## Run Without Install (optional)

The packaged CLI is the primary interface, but local module execution still works:

```bash
python -m app --help
```
