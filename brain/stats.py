"""Numbers for the dashboard. Phone numbers are masked before they leave."""
import json
import sqlite3
from datetime import datetime

from brain.clock import iso, stamp
from brain.db import slot_name
from brain.event_text import describe, describe_escalation
from brain.phone import mask
from brain.windows import window_order

# Paid after a nudge or last call went out for that hold.
RECOVERED = (
    "SELECT COUNT(*) FROM payments p WHERE p.status = 'paid' AND EXISTS ("
    "SELECT 1 FROM actions a WHERE a.hold_ref = p.hold_ref "
    "AND a.kind IN ('payment_nudge', 'last_call') AND a.created_at <= p.paid_at)"
)


def collect(conn: sqlite3.Connection, now: datetime) -> dict:
    def rows(sql, params=()):
        return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def number(sql):
        return conn.execute(sql).fetchone()[0]

    current = stamp(now)
    slots = rows(
        "SELECT slot, "
        "SUM(status = 'free' OR (status = 'held' AND hold_expires_at <= ?)) AS free, "
        "SUM(status = 'held' AND hold_expires_at > ?) AS held, "
        "SUM(status = 'sold') AS sold FROM seats GROUP BY slot ORDER BY slot",
        (current, current),
    )
    escalations = rows(
        "SELECT e.id, e.reason, e.payload, e.created_at, l.phone FROM escalations e "
        "JOIN leads l ON l.id = e.lead_id WHERE e.status = 'pending' ORDER BY e.id"
    )
    refunds = rows(
        "SELECT p.id, p.amount_paise, p.razorpay_payment_id, p.paid_at, l.phone FROM payments p "
        "JOIN leads l ON l.id = p.lead_id WHERE p.status = 'needs_refund' ORDER BY p.id"
    )
    outbox = rows(
        "SELECT id, to_phone AS phone, template, lang, text, status, created_at "
        "FROM outbox ORDER BY id DESC LIMIT 30"
    )
    events = rows("SELECT id, action, payload, created_at FROM events ORDER BY id DESC LIMIT 30")

    for row in slots:
        row["name"] = slot_name(conn, row["slot"])
    slots.sort(key=lambda row: window_order(row["name"]))
    for row in escalations:  # before the phone is masked
        row["payload"] = json.loads(row["payload"])
        row["text"] = describe_escalation(conn, row["reason"], row["payload"], row["phone"])
    for row in escalations + refunds + outbox:
        row["phone"] = mask(row["phone"])
    for row in outbox:
        row["text"] = mask(row["text"])
    for row in events:
        row["text"] = mask(describe(conn, row["action"], json.loads(row["payload"])))
        row["payload"] = mask(row["payload"])
    for row in escalations + refunds + outbox + events:
        for key in ("created_at", "paid_at"):
            if row.get(key):
                row[key] = iso(row[key])

    return {
        "now": iso(current),
        "slots": slots,
        "funnel": {
            "leads": number("SELECT COUNT(*) FROM leads"),
            "held": number("SELECT COUNT(DISTINCT lead_id) FROM actions WHERE kind = 'hold'"),
            "link_sent": number("SELECT COUNT(DISTINCT lead_id) FROM payments WHERE link_sent_at IS NOT NULL"),
            "paid": number("SELECT COUNT(DISTINCT lead_id) FROM payments WHERE status = 'paid'"),
        },
        "revenue_paise": number("SELECT COALESCE(SUM(amount_paise), 0) FROM payments WHERE status = 'paid'"),
        "nudge_recoveries": number(RECOVERED),
        "released_seats": number("SELECT COUNT(*) FROM actions WHERE kind = 'release'"),
        "kipps_synced": number("SELECT COUNT(*) FROM events WHERE action = 'kipps_synced'"),
        "escalations": escalations,
        "needs_refund": refunds,
        "outbox": outbox,
        "events": events,
    }
