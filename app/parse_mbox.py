"""Parse a Gmail Takeout .mbox file into normalised message dicts."""

import mailbox
from email.utils import parseaddr
from email.utils import parsedate_to_datetime

REQUIRED_HEADERS = ("From", "Date", "Message-ID", "X-GM-THRID")


def _get_plain_body(msg) -> str:
    """Extract the first text/plain part from an email message."""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain":
                payload = part.get_payload(decode=True)
                if payload:
                    return payload.decode("utf-8", errors="replace")
        return ""
    payload = msg.get_payload(decode=True)
    if payload:
        return payload.decode("utf-8", errors="replace")
    return ""


def _combine_recipients(msg) -> str:
    """Merge To and Cc headers into a single string."""
    parts = []
    for header in ("To", "Cc"):
        value = msg.get(header, "")
        if value:
            parts.append(value)
    return ", ".join(parts)


def _normalise_recipients(msg, header_name: str) -> str | None:
    values = [value.strip() for value in msg.get_all(header_name, []) if value and value.strip()]
    if not values:
        return None
    return ", ".join(values)


def parse(mbox_path: str) -> tuple[list[dict], dict]:
    """Return normalised message dicts and parser stats from an .mbox file.

    Skips records where required headers are missing (parser artifacts
    caused by body lines starting with 'From ').
    """
    parsed_messages: list[dict] = []
    parser_artifacts = 0

    mbox = mailbox.mbox(mbox_path)
    for msg in mbox:
        # Stray body lines beginning with "From " can be parsed as fake records.
        if any(msg.get(h) is None for h in REQUIRED_HEADERS):
            parser_artifacts += 1
            continue

        body = _get_plain_body(msg).strip()
        if not body:
            continue

        try:
            sent_at = parsedate_to_datetime(msg["Date"]).isoformat()
        except Exception:
            sent_at = msg["Date"]

        sender_name, sender_email = parseaddr(msg["From"])
        to_recipients = _normalise_recipients(msg, "To")
        cc_recipients = _normalise_recipients(msg, "Cc")

        parsed_messages.append({
            "gmail_message_id": msg["Message-ID"].strip(),
            "gmail_thread_id": msg["X-GM-THRID"].strip(),
            "subject": msg.get("Subject", "(no subject)"),
            "sender": msg["From"],
            "sender_name": sender_name or None,
            "sender_email": sender_email or None,
            "recipients": _combine_recipients(msg),
            "to_recipients": to_recipients,
            "cc_recipients": cc_recipients,
            "in_reply_to": msg.get("In-Reply-To"),
            "references_header": msg.get("References"),
            "sent_at": sent_at,
            "body_text": body,
        })

    return parsed_messages, {"parser_artifacts": parser_artifacts}
