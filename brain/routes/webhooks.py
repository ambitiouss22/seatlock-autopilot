"""Razorpay webhook: a paid link turns a seat into a sale."""
import hashlib
import hmac
import json
import sqlite3
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from brain import kipps_contacts, messenger
from brain.clock import get_now, stamp
from brain.config import get_settings
from brain.db import connect, log_event
from brain.escalations import escalate
from brain.lifecycle import confirm, release_expired
from brain.payments import cancel_links, supersede_other_links
from brain.routes.tools import LoggedRoute
from brain.templates import money

router = APIRouter(prefix="/webhooks", route_class=LoggedRoute)


def signature_is_valid(body: bytes, signature: str, secret: str) -> bool:
    # An unset secret rejects everything.
    if not secret:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature.encode(), expected.encode())


def apply_paid(conn: sqlite3.Connection, event_id: str, link: dict,
               razorpay_payment_id: str | None, now: datetime) -> str:
    """Record a paid link exactly once. Returns the outcome."""
    replaced: list[str] = []
    conn.execute("BEGIN IMMEDIATE")
    with conn:  # commits, or rolls back on error
        details = {"event_id": event_id, "payment_link_id": link.get("id")}

        def done(outcome: str) -> str:
            log_event(conn, "razorpay_webhook", {**details, "outcome": outcome}, now)
            return outcome

        if conn.execute("SELECT 1 FROM payments WHERE razorpay_event_id = ?", (event_id,)).fetchone():
            return done("duplicate")

        payment = conn.execute(
            "SELECT * FROM payments WHERE payment_link_id = ? OR reference_id = ?",
            (link.get("id"), link.get("reference_id")),
        ).fetchone()
        if payment is None:
            return done("unknown_link")
        details.update(payment_id=payment["id"], seat_id=payment["seat_id"], lead_id=payment["lead_id"])
        # A replaced link can still be paid, and that money must not be ignored.
        if payment["status"] not in ("created", "superseded"):
            return done("already_processed")
        if link.get("amount_paid") != payment["amount_paise"]:
            return done("amount_mismatch")

        release_expired(conn, now, seat_id=payment["seat_id"], keep_lead=payment["lead_id"])
        sold = conn.execute(
            "UPDATE seats SET status = 'sold', lead_id = ?, tier = ?, hold_expires_at = NULL "
            "WHERE id = ? AND (status = 'free' OR (status = 'held' AND lead_id = ?)) "
            "RETURNING id",
            (payment["lead_id"], payment["tier"], payment["seat_id"], payment["lead_id"]),
        ).fetchall()
        outcome = "paid" if sold else "needs_refund"
        conn.execute(
            "UPDATE payments SET status = ?, razorpay_event_id = ?, razorpay_payment_id = ?, "
            "paid_at = ? WHERE id = ?",
            (outcome, event_id, razorpay_payment_id, stamp(now), payment["id"]),
        )
        if sold:
            conn.execute("UPDATE leads SET status = 'paid' WHERE id = ?", (payment["lead_id"],))
            if payment["hold_ref"]:
                replaced = supersede_other_links(conn, payment["hold_ref"], payment["id"])
            confirm(conn, payment["id"], now)
        else:
            lead = conn.execute("SELECT * FROM leads WHERE id = ?", (payment["lead_id"],)).fetchone()
            escalate(conn, lead, "needs_refund",
                     f"paid {money(payment['amount_paise'])} after the seat was taken; refund needed",
                     {"payment_id": payment["id"]}, f"needs_refund:{payment['id']}", now)
        done(outcome)
    seat = conn.execute("SELECT slot FROM seats WHERE id = ?", (payment["seat_id"],)).fetchone()
    kipps_contacts.notify(conn, "paid" if outcome == "paid" else "refund_due", now,
                          lead_id=payment["lead_id"], slot=seat[0] if seat else None)
    cancel_links(conn, replaced, now)
    return outcome


def handle_event(body: bytes, event_id: str, now: datetime) -> str:
    try:
        event = json.loads(body)
        name = event["event"]
        if name == "payment_link.paid":
            link = event["payload"]["payment_link"]["entity"]
            payment_id = event["payload"].get("payment", {}).get("entity", {}).get("id")
            if not (link.get("id") or link.get("reference_id")):
                raise ValueError("payment link has no id")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=400, detail="Malformed payload") from exc

    conn = connect()
    try:
        if name != "payment_link.paid":
            log_event(conn, "razorpay_webhook", {"event": name, "outcome": "ignored"}, now)
            return "ignored"
        outcome = apply_paid(conn, event_id, link, payment_id, now)
        messenger.deliver(conn, now)
        return outcome
    finally:
        conn.close()


@router.post("/razorpay", name="razorpay_webhook")
async def razorpay_webhook(
    request: Request, now: Annotated[datetime, Depends(get_now)]
) -> dict[str, str]:
    body = await request.body()  # the signature covers these exact bytes
    signature = request.headers.get("X-Razorpay-Signature", "")
    if not signature_is_valid(body, signature, get_settings().razorpay_webhook_secret):
        raise HTTPException(status_code=400, detail="Invalid signature")
    event_id = request.headers.get("X-Razorpay-Event-Id") or hashlib.sha256(body).hexdigest()
    return {"status": await run_in_threadpool(handle_event, body, event_id, now)}
