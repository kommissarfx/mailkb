# Inbox AI Knowledge Base

A local CLI tool that ingests a Gmail Takeout `.mbox` export, indexes it with SQLite FTS5, and answers natural-language questions with source citations using Claude or LLMAPI.

## Quick Start

```bash
# 1) Clone and set up (installs dependencies + ingests mailbox)
git clone https://github.com/kommissarfx/mailkb.git
cd mailkb
bash setup.sh

# 2) During setup, choose provider (Claude/LLMAPI) and paste the matching API key when prompted
# setup.sh writes values directly to .env for you

# 3) Open a new terminal and launch the app
mailkb
```

After setup, `mailkb` should work without manually activating `.venv`. If your terminal cannot find `mailkb`, `setup.sh` prints the exact `PATH` line to add to `~/.zshrc`.

## How to Run

The bundled mailbox is ingested automatically during `setup.sh`, so after installation you can start asking questions right away.

### Ask — AI-powered Q&A

**Interactive mode** — launch the app menu and select Ask:

```bash
mailkb
```

Type a natural-language question about the inbox. The app finds relevant emails, sends them to the AI model, and returns an answer with source citations (thread subject, sender, date). After each answer, you can view the full source emails, ask another question, or return to the menu.

**One-shot mode** — ask directly from the terminal:

```bash
mailkb ask "Who is responsible for the CRM migration?"
```

Same retrieval and citation logic, single answer printed to stdout. Useful for quick searches.

### Other commands

- `mailkb search "budget"` — browse matching emails by keyword without calling the AI model. 
- `mailkb help` — full command list and interactive-mode reference.

### Re-ingesting data

To ingest a different `.mbox` file (not needed for the bundled mailbox):

```bash
mailkb ingest "<path-to-mbox>"
```

## Tech stack

**Language: Python**

Python was the natural choice for this project — it has a strong ecosystem of libraries for parsing email files, working with local databases, and integrating with LLM providers. It's also readable and easy to run locally. Compared to JavaScript (more overhead for this type of data work) and Go (slower to build with, fewer AI integrations), Python offered the best balance of speed, simplicity, and available set of tools.

**Storage: SQLite + FTS5**

It requires no external setup — no database server, no cloud service, no additional credentials. The entire mailbox is stored in a single local file that is easy to inspect, rebuild, or share. 
FTS5 handles exact-match search well, which is exactly what's needed for factual questions about names, dates, budgets, and project references in this mailbox. Compared to a vector database (Pinecone, Chroma) — which adds infrastructure complexity and works better for large, semantically diverse content — and full-context injection (sending all emails to the model at once, no traceability), SQLite+FTS5 offered the cleanest, most balanced solution for this use case.

**Retrieval: Iterative lexical RAG**

Rather than a single-pass keyword search, the retrieval pipeline uses a two-pass approach with AI-assisted query refinement:

1. Detect the question type: factual (single best answer) or synthesis (broad summary across multiple threads). Synthesis questions — "list all...", "summarize...", "what changed..." — automatically cast a wider net.
2. Run FTS5 search on the original question, with stemming and lemmatization applied for better matching so variations like "left" and "leaving" match the same results.
3. Score and rank candidate email threads.
4. If a strong match is found, proceed directly to answer generation.
5. If confidence is low, the AI generates 2–4 rephrased variants of the question and the search runs again with all variants combined.
6. Generate an answer from the top-ranked evidence.
7. Validate that the answer is actually supported by the retrieved emails.
8. Cross-check which specific sources were used and show only those as citations.

This keeps retrieval flexible and improves accuracy when the user's phrasing doesn't match the exact wording in the emails.

**AI provider: Multi-provider (LLMAPI/Claude)** 

I picked LLMAPI as the main provider because it offers a wide range of models including free ones and the setup is simple. I also added Claude as a fallback option.
For models, I chose smaller frontier models — Gemini 3 Flash and Claude Haiku 4.5 — as a balanced options between cost and accuracy. Both deliver strong results for factual Q&A on a small mailbox without the overhead of larger models. 

Provider and API key can be changed at any time from the interactive menu without editing files.

**Interface: CLI**

Avoids frontend build tooling (React/Vite/etc.) and server infrastructure (Flask/FastAPI). Keeps implementation effort focused on retrieval quality, citation accuracy, and the AI pipeline — the core value of the assignment. Arrow-key interactive menus via `prompt_toolkit` give a clean user experience without building a full TUI framework.

**Key libraries:**
- `prompt_toolkit` — interactive arrow-key menus and styled terminal output.
- `anthropic` — Claude provider SDK.
- `snowballstemmer` — word stemming for better keyword matching during retrieval.
- `python-dotenv` — reads API keys and provider settings from the `.env` file at startup.
- `certifi` — trusted SSL certificate bundle, required for reliable LLMAPI connections on macOS.
- `mailbox` — Python stdlib `.mbox` parser.
- `sqlite3` — Python stdlib, no external database dependency.
## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `LLM_PROVIDER` | No | `claude` or `llmapi` (defaults to `claude` if unset) |
| `ANTHROPIC_API_KEY` | Yes for Claude | API key from Anthropic Console |
| `ANTHROPIC_MODEL` | No | Claude model alias or snapshot (`claude-haiku-4-5` by default) |
| `LLMAPI_API_KEY` | Yes for LLMAPI | API key from LLMAPI ([app.llmapi.ai/api-keys](https://app.llmapi.ai/api-keys)) |
| `LLMAPI_MODEL` | No | LLMAPI model name (`gemini-3-flash-preview` by default) |
