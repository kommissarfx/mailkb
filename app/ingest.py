"""Ingest parsed messages into SQLite and populate the FTS5 index."""

import sqlite3


def ingest_messages(conn: sqlite3.Connection, messages: list[dict]) -> dict:
    """Upsert threads and messages, then rebuild the FTS index.

    Returns counts: {"threads": int, "messages": int, "duplicates": int}.
    """
    cur = conn.cursor()
    thread_count = 0
    msg_count = 0
    duplicates = 0

    for msg in messages:
        # Upsert thread
        cur.execute(
            """INSERT INTO threads (gmail_thread_id, subject)
               VALUES (?, ?)
               ON CONFLICT(gmail_thread_id) DO NOTHING""",
            (msg["gmail_thread_id"], msg["subject"]),
        )
        if cur.rowcount == 1:
            thread_count += 1

        # Upsert message
        try:
            cur.execute(
                """INSERT INTO messages
                   (gmail_message_id, gmail_thread_id, subject,
                    sender, sender_name, sender_email,
                    recipients, to_recipients, cc_recipients,
                    in_reply_to, references_header,
                    sent_at, body_text)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(gmail_message_id) DO NOTHING""",
                (
                    msg["gmail_message_id"],
                    msg["gmail_thread_id"],
                    msg["subject"],
                    msg["sender"],
                    msg.get("sender_name"),
                    msg.get("sender_email"),
                    msg["recipients"],
                    msg.get("to_recipients"),
                    msg.get("cc_recipients"),
                    msg.get("in_reply_to"),
                    msg.get("references_header"),
                    msg["sent_at"],
                    msg["body_text"],
                ),
            )
            if cur.rowcount == 1:
                msg_count += 1
            else:
                duplicates += 1
        except sqlite3.IntegrityError:
            duplicates += 1

    # Rebuild FTS index from the content table (messages)
    cur.execute("INSERT INTO message_fts(message_fts) VALUES('rebuild')")

    conn.commit()
    return {"threads": thread_count, "messages": msg_count, "duplicates": duplicates}


def mailbox_summary(conn: sqlite3.Connection) -> dict:
    row = conn.execute(
        """SELECT
               COUNT(*) AS messages,
               COUNT(DISTINCT gmail_thread_id) AS threads,
               MIN(substr(sent_at, 1, 10)) AS min_date,
               MAX(substr(sent_at, 1, 10)) AS max_date,
               COUNT(DISTINCT COALESCE(NULLIF(sender_email, ''), sender)) AS unique_senders
           FROM messages"""
    ).fetchone()

    return {
        "messages": row[0] or 0,
        "threads": row[1] or 0,
        "min_date": row[2] or "n/a",
        "max_date": row[3] or "n/a",
        "unique_senders": row[4] or 0,
    }
