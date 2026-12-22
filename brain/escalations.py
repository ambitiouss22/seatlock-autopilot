"""Cases the owner has to decide, and the messages that ask for that decision."""
import json
import sqlite3
from datetime import datetime

from brain import kipps_contacts, messenger
from brain.clock import stamp
from brain.config import get_settings
from brain.db import log_event
from brain.phone import digits


def escalate(conn: sqlite3.Connection, lead, reason: str, summary: str, payload: dict,
             dedupe_key: str, now: datetime) -> int:
    """Open an escalation and message the owner. Call inside a transaction.

    While one with the same dedupe_key is pending, returns it and sends nothing.
    """
    existing = conn.execute(
        "SELECT id FROM escalations WHERE dedupe_key = ? AND status = 'pending'", (dedupe_key,)
    ).fetchone()
    if existing:
        return existing["id"]

    escalation_id = conn.execute(
        "INSERT INTO escalations (lead_id, reason, payload, created_at, dedupe_key) "
        "VALUES (?, ?, ?, ?, ?) RETURNING id",
        (lead["id"], reason, json.dumps(payload), stamp(now), dedupe_key),
    ).fetchall()[0][0]
    log_event(conn, "escalation_created",
              {"escalation_id": escalation_id, "lead_id": lead["id"], "reason": reason}, now)

    if reason != "needs_refund":  # a refund is reported as refund_due by the webhook
        kipps_contacts.notify(conn, "needs_owner", now, lead_id=lead["id"])

    owner = digits(get_settings().owner_phone)
    if owner:
        messenger.queue(conn, {"phone": owner, "lang": "en"}, "owner_approval_request",
                        {"escalation_id": escalation_id, "summary": f"+{lead['phone']} {summary}"}, now)
    else:
        log_event(conn, "owner_not_configured", {"escalation_id": escalation_id}, now)
    return escalation_id
