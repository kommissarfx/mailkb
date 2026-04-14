# Gmail .mbox AI Q&A Knowledge Base

A local CLI tool that ingests a Gmail Takeout `.mbox` export, indexes it with SQLite FTS5, and answers natural-language questions with source citations using Gemini.

## Quick Start

```bash
# 1) Clone and run one-command setup (installs dependencies + ingests mailbox)
git clone https://github.com/kommissarfx/mailkb.git
cd mailkb
bash setup.sh

# 2) Add your API key to .env
# Edit .env and set GEMINI_API_KEY from https://aistudio.google.com/apikey

# 3) Activate the environment and ask questions
source .venv/bin/activate
mailkb ask "What CRM did the team choose?"
```

> `source .venv/bin/activate` is needed once per terminal session — it switches your shell to use the installed `mailkb` command.

## Public Commands

The CLI is intentionally minimal and tuned for this assignment mailbox.

### 1) `ingest`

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

### 2) `ask`

```bash
mailkb ask "<question>"
```

Main assignment command: retrieves evidence from the mailbox and generates a grounded answer with citations.

### 3) `chat`

```bash
mailkb chat
```

Interactive follow-up mode. The assistant keeps conversation history, rewrites follow-up turns into standalone retrieval queries, and answers with grounded sources.

### 4) `search`

```bash
mailkb search "<query>"
```

Evidence-inspection command. Shows retrieved email evidence without calling the model.

## Retrieval Policy

Answer generation uses thread-aware evidence expansion tuned for this mailbox:

1. First pass: message-level FTS retrieval (`top_k = 6`)
2. Select top 2 distinct threads from those hits
3. Expand to all messages from those threads in chronological order
4. Deduplicate by `gmail_message_id`
5. Send final expanded bundle to Gemini

This improves “final decision” and “why” answers by preserving short thread context.

## Data Model Notes

`messages` preserves both legacy and richer metadata fields:

- Existing: `sender`, `recipients`, `subject`, `sent_at`, `body_text`, `gmail_message_id`, `gmail_thread_id`
- Added: `sender_name`, `sender_email`, `to_recipients`, `cc_recipients`, `in_reply_to`, `references_header`

These fields support cleaner citations and stronger thread-relationship context without changing the core architecture.

## Design Choices (short)

- **SQLite + FTS5**: best fit for a small mailbox corpus; no external infrastructure.
- **CLI over web UI**: keeps focus on retrieval quality and reviewer setup speed.
- **Gemini API**: simple API-key setup and lightweight SDK.
- **Parser artifact handling**: skips malformed `.mbox` records caused by stray `From ` boundaries.

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `GEMINI_API_KEY` | Yes | API key from Google AI Studio |
| `GEMINI_MODEL` | No | Gemini model name (optional override) |

## Run Without Install (optional)

The packaged CLI is the primary interface, but local module execution still works:

```bash
python -m app --help
```
