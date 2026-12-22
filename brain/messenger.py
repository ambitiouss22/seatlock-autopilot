"""Outbox messaging. Queue inside the caller's transaction; deliver after it commits."""
import sqlite3
from datetime import datetime

from brain import kipps
from brain.clock import stamp
from brain.db import log_event, slot_name
from brain.templates import render


def queue(conn: sqlite3.Connection, lead, template: str, variables: dict, now: datetime) -> int:
    """Add a message to the outbox. lead has phone, and id and lang for real leads."""
    lead = dict(lead)
    lang = lead.get("lang") or "hinglish"
    if "slot" in variables:
        variables = {**variables, "slot": slot_name(conn, variables["slot"])}
    rows = conn.execute(
        "INSERT INTO outbox (lead_id, to_phone, template, lang, text, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
        (lead.get("id"), lead["phone"], template, lang, render(template, lang, variables), stamp(now)),
    ).fetchall()
    return rows[0][0]


def deliver(conn: sqlite3.Connection, now: datetime) -> None:
    """Send everything queued. Each row is claimed first, so it goes out once."""
    queued = conn.execute("SELECT id FROM outbox WHERE status = 'queued' ORDER BY id").fetchall()
    for (message_id,) in queued:
        rows = conn.execute(
            "UPDATE outbox SET status = 'sending' WHERE id = ? AND status = 'queued' "
            "RETURNING to_phone, text, template",
            (message_id,),
        ).fetchall()
        if not rows:
            continue
        phone, text, template = rows[0]
        details = {"outbox_id": message_id, "template": template}
        try:
            kipps.send_message(phone, text)
        except Exception as exc:  # a send failure must never undo a sale or a hold
            conn.execute("UPDATE outbox SET status = 'failed' WHERE id = ?", (message_id,))
            log_event(conn, "message_failed", {**details, "error": type(exc).__name__}, now)
        else:
            conn.execute(
                "UPDATE outbox SET status = 'sent', sent_at = ? WHERE id = ?",
                (stamp(now), message_id),
            )
            log_event(conn, "message_sent", details, now)


def send(conn: sqlite3.Connection, lead, template: str, variables: dict, now: datetime) -> None:
    """Queue one message and deliver it. Don't call this inside a transaction."""
    queue(conn, lead, template, variables, now)
    deliver(conn, now)
