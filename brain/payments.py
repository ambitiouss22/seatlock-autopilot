"""Payment links for held seats, at list price or discounted."""
import logging
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from brain import kipps_contacts
from brain.clock import iso, stamp
from brain.db import connect, log_event
from brain.phone import normalize
from brain.razorpay_svc import PaymentLinkError, cancel_payment_link, create_payment_link

# Razorpay rejects a link expiring less than 15 minutes ahead, so creating one
# moves the hold to this long from now and the link expires with it.
LINK_HOLD_MINUTES = 16
# How long a request waits for a link that is already being created for the same hold.
LINK_WAIT_SECONDS = 35
log = logging.getLogger("uvicorn.error")

# One lock per hold, so a hold never gets two links. In memory: run a single server process.
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _hold_lock(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def link_result(payment: sqlite3.Row) -> dict:
    result = {
        "short_url": payment["short_url"],
        "amount_paise": payment["amount_paise"],
        "expires_at": iso(payment["hold_expires_at"]),
    }
    if payment["discount_percent"]:
        result["discount_percent"] = payment["discount_percent"]
    return result


def _mark_link_sent(conn: sqlite3.Connection, payment: sqlite3.Row, now: datetime) -> None:
    conn.execute("UPDATE leads SET status = 'link_sent' WHERE id = ? AND status != 'paid'",
                 (payment["lead_id"],))
    log_event(conn, "create_payment_link",
              {"payment_id": payment["id"], "reference_id": payment["reference_id"],
               "discount_percent": payment["discount_percent"], "reused": False}, now)


def cancel_links(conn: sqlite3.Connection, link_ids: list[str], now: datetime) -> None:
    """Best effort: a payment on a link that survives is still handled by the webhook."""
    for link_id in link_ids:
        try:
            cancel_payment_link(link_id)
        except Exception as exc:
            log_event(conn, "cancel_link_failed",
                      {"payment_link_id": link_id, "error": type(exc).__name__}, now)


def supersede_other_links(conn: sqlite3.Connection, hold_ref: str, payment_id: int) -> list[str]:
    rows = conn.execute(
        "UPDATE payments SET status = 'superseded' "
        "WHERE hold_ref = ? AND status = 'created' AND id != ? RETURNING payment_link_id",
        (hold_ref, payment_id),
    ).fetchall()
    return [row[0] for row in rows]


def create_link_for_hold(
    conn: sqlite3.Connection,
    phone: str,
    now: datetime,
    discount_percent: int = 0,
    owner_approved: bool = False,
    send: bool = True,
) -> dict:
    """Return the payment link for this lead's active hold, creating it if needed.

    Without the owner, a hold gets one discount: asking again returns the same link.
    send=False only prepares the link: it does not count as sent until someone asks for it.
    """
    number = normalize(phone)
    hold = conn.execute(
        "SELECT s.id, s.hold_ref FROM seats s JOIN leads l ON l.id = s.lead_id "
        "WHERE l.phone = ? AND s.status = 'held' AND s.hold_expires_at > ?",
        (number, stamp(now)),
    ).fetchone()
    if hold is None:
        raise HTTPException(status_code=404, detail="No active hold for this phone")
    lock = _hold_lock(hold["hold_ref"] or f"seat-{hold['id']}")
    if not lock.acquire(timeout=LINK_WAIT_SECONDS):
        raise HTTPException(status_code=503,
                            detail="The payment link is still being created; try again shortly")
    try:
        result = _link_for_hold(conn, number, now, discount_percent, owner_approved, send)
    finally:
        lock.release()
    if send:
        kipps_contacts.notify(conn, "link_sent", now, phone=number)
    return result


def precreate_link(phone: str, now: datetime) -> None:
    """Prepare the link right after a hold, on its own connection. Never raises."""
    try:
        conn = connect()
        try:
            create_link_for_hold(conn, phone, now, send=False)
        except HTTPException:
            pass  # the hold has gone, or the failure is already in the events table
        except Exception as exc:
            log_event(conn, "link_precreate_failed", {"error": type(exc).__name__}, now)
        finally:
            conn.close()
    except Exception as exc:  # even the events table is out of reach
        log.error("Could not prepare a payment link: %s", type(exc).__name__)


def _link_for_hold(conn: sqlite3.Connection, number: str, now: datetime,
                   discount_percent: int, owner_approved: bool, send: bool) -> dict:

    conn.execute("BEGIN IMMEDIATE")
    with conn:
        hold = conn.execute(
            "SELECT s.id AS seat_id, s.lead_id, s.tier, s.hold_expires_at, s.hold_ref, "
            "l.phone, l.name, p.amount_paise "
            "FROM seats s JOIN leads l ON l.id = s.lead_id JOIN price_tiers p ON p.tier = s.tier "
            "WHERE l.phone = ? AND s.status = 'held' AND s.hold_expires_at > ?",
            (number, stamp(now)),
        ).fetchone()
        if hold is None:
            raise HTTPException(status_code=404, detail="No active hold for this phone")

        hold_ref = hold["hold_ref"]
        if not hold_ref:  # held before hold_ref existed
            hold_ref = uuid.uuid4().hex
            conn.execute("UPDATE seats SET hold_ref = ? WHERE id = ?", (hold_ref, hold["seat_id"]))

        current = conn.execute(
            "SELECT * FROM payments WHERE hold_ref = ? AND lead_id = ? AND status = 'created' "
            "ORDER BY id DESC LIMIT 1",
            (hold_ref, hold["lead_id"]),
        ).fetchone()
        if current and (
            not discount_percent
            or current["discount_percent"] >= discount_percent
            or (current["discount_percent"] and not owner_approved)
        ):
            if send and current["link_sent_at"] is None:  # prepared earlier, going out now
                conn.execute("UPDATE payments SET link_sent_at = ? WHERE id = ?",
                             (stamp(now), current["id"]))
                _mark_link_sent(conn, current, now)
            elif send:
                log_event(conn, "create_payment_link",
                          {"payment_id": current["id"], "reused": True}, now)
            return link_result(current)

        expires_at = conn.execute(
            "UPDATE seats SET hold_expires_at = ? WHERE id = ? RETURNING hold_expires_at",
            (stamp(now + timedelta(minutes=LINK_HOLD_MINUTES)), hold["seat_id"]),
        ).fetchall()[0][0]

    amount = hold["amount_paise"] - hold["amount_paise"] * discount_percent // 100

    # Outside the transaction: a slow API call must not hold the write lock.
    try:
        link = create_payment_link(
            lead={"id": hold["lead_id"], "phone": hold["phone"], "name": hold["name"]},
            seat={"id": hold["seat_id"], "hold_ref": hold_ref, "hold_expires_at": expires_at},
            amount_paise=amount,
        )
    except Exception as exc:
        # No link went out, so put the hold back to its earlier expiry.
        conn.execute(
            "UPDATE seats SET hold_expires_at = ? "
            "WHERE id = ? AND status = 'held' AND hold_ref = ? AND hold_expires_at = ? "
            "AND NOT EXISTS (SELECT 1 FROM payments WHERE hold_ref = ? AND hold_expires_at = ?)",
            (hold["hold_expires_at"], hold["seat_id"], hold_ref, expires_at, hold_ref, expires_at),
        )
        details = exc.details if isinstance(exc, PaymentLinkError) else {"error": type(exc).__name__}
        log_event(conn, "payment_link_failed", {"seat_id": hold["seat_id"], **details}, now)
        raise HTTPException(status_code=502, detail="Could not create the payment link") from exc

    replaced: list[str] = []
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        # A link found from an earlier try expires sooner; the hold must not outlast it.
        if "expire_by" in link:
            link_expires = stamp(datetime.fromtimestamp(link["expire_by"], timezone.utc))
            if link_expires < expires_at:
                expires_at = link_expires
                conn.execute(
                    "UPDATE seats SET hold_expires_at = ? "
                    "WHERE id = ? AND status = 'held' AND hold_ref = ?",
                    (expires_at, hold["seat_id"], hold_ref),
                )
        conn.execute(
            "INSERT OR IGNORE INTO payments (lead_id, seat_id, amount_paise, status, "
            "reference_id, payment_link_id, short_url, tier, hold_expires_at, hold_ref, "
            "link_sent_at, discount_percent, created_at) "
            "VALUES (?, ?, ?, 'created', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (hold["lead_id"], hold["seat_id"], amount, link["reference_id"], link["id"],
             link["short_url"], hold["tier"], expires_at, hold_ref,
             stamp(now) if send else None, discount_percent, stamp(now)),
        )
        payment = conn.execute(
            "SELECT * FROM payments WHERE reference_id = ?", (link["reference_id"],)
        ).fetchone()
        # A full-price call racing a discount must not replace the discounted link.
        discounted = conn.execute(
            "SELECT * FROM payments WHERE hold_ref = ? AND status = 'created' "
            "AND discount_percent > ? ORDER BY id DESC LIMIT 1",
            (hold_ref, discount_percent),
        ).fetchone()
        if discounted:
            conn.execute("UPDATE payments SET status = 'superseded' WHERE id = ?", (payment["id"],))
            replaced, payment = [link["id"]], discounted
        else:
            replaced = supersede_other_links(conn, hold_ref, payment["id"])
        if send:
            _mark_link_sent(conn, payment, now)
        else:
            log_event(conn, "link_prepared",
                      {"payment_id": payment["id"], "lead_id": hold["lead_id"]}, now)
    cancel_links(conn, replaced, now)
    return link_result(payment)
