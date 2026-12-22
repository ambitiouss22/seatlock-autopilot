"""Timed follow-ups: nudge, last call, release, confirmation. Each fires once per hold."""
import math
import sqlite3
from datetime import datetime, timedelta

from brain import kipps_contacts, messenger
from brain.clock import parse, stamp
from brain.db import log_event

NUDGE_AFTER = timedelta(minutes=5)
LAST_CALL_AFTER = timedelta(minutes=10)


def once(conn: sqlite3.Connection, key: str, kind: str, lead_id: int, hold_ref: str | None,
         now: datetime) -> bool:
    """Claim an action. False if it already happened."""
    cursor = conn.execute(
        "INSERT OR IGNORE INTO actions (key, kind, lead_id, hold_ref, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (key, kind, lead_id, hold_ref, stamp(now)),
    )
    return cursor.rowcount == 1


def release_expired(conn: sqlite3.Connection, now: datetime, seat_id: int | None = None,
                    keep_lead: int | None = None) -> int:
    """Free expired holds and queue seat_released. Call inside a transaction.

    seat_id limits it to one seat; keep_lead leaves that lead's hold alone.
    """
    where, params = "status = 'held' AND hold_expires_at <= ?", [stamp(now)]
    if seat_id is not None:
        where, params = where + " AND id = ?", params + [seat_id]
    if keep_lead is not None:
        where, params = where + " AND lead_id != ?", params + [keep_lead]
    seats = conn.execute(
        f"UPDATE seats SET status = 'free', hold_expires_at = NULL WHERE {where} "
        "RETURNING id, slot, seat_no, lead_id, hold_ref",
        params,
    ).fetchall()

    for seat in seats:
        if seat["lead_id"] is None:
            continue
        ref = seat["hold_ref"] or f"seat-{seat['id']}-{stamp(now)}"
        if once(conn, f"released:{ref}", "release", seat["lead_id"], ref, now):
            lead = conn.execute("SELECT * FROM leads WHERE id = ?", (seat["lead_id"],)).fetchone()
            conn.execute(
                "UPDATE leads SET status = 'released' WHERE id = ? AND status != 'paid'",
                (lead["id"],),
            )
            messenger.queue(conn, lead, "seat_released",
                            {"seat_no": seat["seat_no"], "slot": seat["slot"]}, now)
            log_event(conn, "seat_released", {"seat_id": seat["id"], "lead_id": lead["id"]}, now)
            kipps_contacts.notify(conn, "released", now, lead_id=lead["id"], slot=seat["slot"])
    return len(seats)


def confirm(conn: sqlite3.Connection, payment_id: int, now: datetime) -> bool:
    """Queue seat_confirmed for a paid payment, once. Call inside a transaction."""
    row = conn.execute(
        "SELECT p.lead_id, p.hold_ref, s.slot, s.seat_no FROM payments p "
        "JOIN seats s ON s.id = p.seat_id WHERE p.id = ? AND p.status = 'paid'",
        (payment_id,),
    ).fetchone()
    if row is None or not once(conn, f"confirmed:{payment_id}", "seat_confirmed",
                               row["lead_id"], row["hold_ref"], now):
        return False
    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (row["lead_id"],)).fetchone()
    messenger.queue(conn, lead, "seat_confirmed",
                    {"seat_no": row["seat_no"], "slot": row["slot"]}, now)
    log_event(conn, "seat_confirmed", {"payment_id": payment_id, "lead_id": lead["id"]}, now)
    return True


def _follow_ups(conn: sqlite3.Connection, now: datetime) -> dict:
    counts = {"nudges": 0, "last_calls": 0}
    # One row per unpaid hold: its current link, timed from the first link sent.
    rows = conn.execute(
        "SELECT p.short_url, p.hold_ref, s.hold_expires_at, l.id, l.phone, l.lang, "
        "(SELECT MIN(link_sent_at) FROM payments f WHERE f.hold_ref = p.hold_ref) AS first_sent "
        "FROM payments p "
        "JOIN seats s ON s.id = p.seat_id AND s.hold_ref = p.hold_ref AND s.lead_id = p.lead_id "
        "JOIN leads l ON l.id = p.lead_id "
        "WHERE p.status = 'created' AND s.status = 'held' AND s.hold_expires_at > ? "
        "AND p.link_sent_at IS NOT NULL",
        (stamp(now),),
    ).fetchall()
    for row in rows:
        age = now - parse(row["first_sent"])
        ref = row["hold_ref"]
        if age >= LAST_CALL_AFTER:
            if not once(conn, f"last_call:{ref}", "last_call", row["id"], ref, now):
                continue
            # A late tick must not send the earlier nudge afterwards.
            once(conn, f"payment_nudge:{ref}", "nudge_skipped", row["id"], ref, now)
            template, counter = "last_call", "last_calls"
        elif age >= NUDGE_AFTER:
            if not once(conn, f"payment_nudge:{ref}", "payment_nudge", row["id"], ref, now):
                continue
            template, counter = "payment_nudge", "nudges"
        else:
            continue
        minutes = math.ceil((parse(row["hold_expires_at"]) - now).total_seconds() / 60)
        messenger.queue(conn, row, template, {"minutes": minutes, "url": row["short_url"]}, now)
        log_event(conn, template, {"lead_id": row["id"], "minutes_left": minutes}, now)
        kipps_contacts.notify(conn, "nudged", now, lead_id=row["id"])
        counts[counter] += 1
    return counts


def tick(conn: sqlite3.Connection, now: datetime) -> dict:
    """Run every due action. Safe to repeat."""
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        counts = {"released": release_expired(conn, now), **_follow_ups(conn, now)}
        paid = conn.execute(
            "SELECT id FROM payments WHERE status = 'paid' AND paid_at IS NOT NULL"
        ).fetchall()
        counts["confirmed"] = sum(confirm(conn, row["id"], now) for row in paid)
        if any(counts.values()):
            log_event(conn, "tick", counts, now)
    messenger.deliver(conn, now)
    return counts
