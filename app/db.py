"""SQLite schema and connection helpers."""

import sqlite3
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS threads (
    id              INTEGER PRIMARY KEY,
    gmail_thread_id TEXT UNIQUE NOT NULL,
    subject         TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    id               INTEGER PRIMARY KEY,
    gmail_message_id TEXT UNIQUE NOT NULL,
    gmail_thread_id  TEXT NOT NULL,
    subject          TEXT,
    sender           TEXT NOT NULL,
    sender_name      TEXT,
    sender_email     TEXT,
    recipients       TEXT NOT NULL,
    to_recipients    TEXT,
    cc_recipients    TEXT,
    in_reply_to      TEXT,
    references_header TEXT,
    sent_at          TEXT NOT NULL,
    body_text        TEXT NOT NULL,
    FOREIGN KEY (gmail_thread_id) REFERENCES threads(gmail_thread_id)
);

CREATE VIRTUAL TABLE IF NOT EXISTS message_fts USING fts5(
    gmail_message_id UNINDEXED,
    gmail_thread_id  UNINDEXED,
    subject,
    sender,
    recipients,
    sent_at          UNINDEXED,
    body_text,
    content='messages',
    content_rowid='id'
);
"""

_MESSAGE_OPTIONAL_COLUMNS = {
    "sender_name": "TEXT",
    "sender_email": "TEXT",
    "to_recipients": "TEXT",
    "cc_recipients": "TEXT",
    "in_reply_to": "TEXT",
    "references_header": "TEXT",
}


def _ensure_message_columns(conn: sqlite3.Connection) -> None:
    existing_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(messages)").fetchall()
    }
    for column_name, column_type in _MESSAGE_OPTIONAL_COLUMNS.items():
        if column_name in existing_columns:
            continue
        conn.execute(f"ALTER TABLE messages ADD COLUMN {column_name} {column_type}")


def connect(db_path: str) -> sqlite3.Connection:
    """Open (or create) the database and ensure the schema exists."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA_SQL)
    _ensure_message_columns(conn)
    return conn
