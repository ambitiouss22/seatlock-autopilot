"""Objections, discounts and the owner's replies. Shares the /tools router and its auth."""
import json
import re
import sqlite3
from datetime import datetime

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

from brain import messenger
from brain.clock import parse, stamp
from brain.config import get_settings
from brain.db import log_event, slot_name
from brain.escalations import escalate
from brain.lifecycle import once
from brain.payments import LINK_HOLD_MINUTES, create_link_for_hold
from brain.phone import digits, normalize
from brain.routes.tools import Db, Now, ensure_lead, hold_seat, router
from brain.templates import money

OBJECTIONS_BEFORE_ESCALATION = 3
STRATEGIES = {
    "price": "Acknowledge it. Explain that the booking advance is adjusted against the service bill. "
             "Only if they still object, offer a reduced advance, no more than "
             "allowed_discount_percent, using request_discount.",
    "time": "Ask which time suits them and offer only the windows check_availability returns.",
    "think": "Respect it. Say the chair is held for a limited time and ask what is unclear.",
    "trust": "Stay factual. Offer to connect them with the salon team. Promise no results.",
    "other": "Ask one short question to understand the concern, then answer only what you know.",
    "special_request": "Say the salon owner has to confirm this, and that you will let them know. "
                       "Do not promise it.",
}
OWNER_COMMAND = re.compile(r"\s*(approve|reject)\s+#?(\d{1,9})\s*[.!]?\s*", re.IGNORECASE)


TYPE_SYNONYMS = {
    "price": "price", "expensive": "price", "costly": "price", "mehenga": "price",
    "time": "time", "timing": "time", "late": "time", "schedule": "time",
    "think": "think", "later": "think", "sochna": "think", "soch": "think",
    "trust": "trust", "genuine": "trust", "fake": "trust",
    "special_request": "special_request", "bridal": "special_request",
    "group": "special_request", "party": "special_request",
}
MESSAGES = {
    "price": "Noted. Reply with empathy and offer the cheaper slot or the reduced advance.",
    "time": "Noted. Ask which time suits them and offer only the windows check_availability returns.",
    "think": "Noted. Respect it, mention the chair is held for a limited time, and ask what is unclear.",
    "trust": "Noted. Stay factual and offer to connect them with the salon team.",
    "other": "Noted. Ask one short question to understand the concern.",
    "special_request": "Noted. Tell them the salon owner will confirm this; do not promise it.",
}


def clean_type(value: object) -> str:
    key = str(value or "").strip().lower().replace(" ", "_").replace("-", "_")
    return TYPE_SYNONYMS.get(key, "other")


def clean_bool(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "y", "1"}
    if isinstance(value, (bool, int, float)):
        return bool(value) and value not in (0, 0.0)
    return False


def clean_phone(value: object) -> str | None:
    number = digits(str(value or ""))
    if len(number) == 10:  # a bare Indian mobile number
        number = "91" + number
    return number if 8 <= len(number) <= 15 else None


def _objection_error(error: str, message: str) -> dict:
    return {"ok": False, "error": error, "message": message}


class DiscountRequest(BaseModel):
    phone: str
    percent: int = Field(ge=1, le=90)


class OwnerReply(BaseModel):
    from_phone: str
    text: str = Field(max_length=200)


@router.post("/log_objection", name="log_objection")
async def log_objection(request: Request, db: Db, now: Now) -> dict:
    """Tolerant on purpose: an LLM calls this, so odd input is cleaned up, never a 422."""
    try:
        raw = await request.json()
    except Exception:
        raw = None
    if not isinstance(raw, dict):
        return _objection_error("invalid_body", "Could not read the request. Send phone, type and text.")

    number = clean_phone(raw.get("phone"))
    if number is None:
        return _objection_error("invalid_phone", "The phone number is not valid. Ask for it again.")
    kind = clean_type(raw.get("type"))
    text = raw.get("text")
    text = "" if text is None else str(text)[:1000]
    angry = clean_bool(raw.get("angry"))

    try:
        escalations = _record_objection(db, number, kind, text, angry, now)
    except sqlite3.Error:
        return _objection_error("storage_error", "Could not save the objection. Carry on with the chat.")
    messenger.deliver(db, now)

    message = MESSAGES[kind]
    if angry:
        message += " They sound angry, so be extra gentle; the owner has been told."
    result: dict = {"ok": True, "type": kind, "strategy": STRATEGIES[kind], "message": message,
                    "escalation_ids": escalations}
    if kind == "price":
        result["allowed_discount_percent"] = get_settings().discount_cap_percent
    return result


def _record_objection(db: sqlite3.Connection, number: str, kind: str, text: str, angry: bool,
                      now: datetime) -> list:
    escalations = []
    db.execute("BEGIN IMMEDIATE")
    with db:
        lead = ensure_lead(db, number)
        db.execute(
            "INSERT INTO objections (lead_id, type, text, created_at) VALUES (?, ?, ?, ?)",
            (lead["id"], kind, text, stamp(now)),
        )
        if angry:
            escalations.append(escalate(
                db, lead, "angry", "seems angry and may need a call", {"type": kind},
                f"angry:{lead['id']}", now))
        if kind == "special_request":  # a bridal trial or group booking: the owner decides
            asked = text[:200]
            escalations.append(escalate(
                db, lead, "special_request", f"has a special request: {asked}", {"text": asked},
                f"special:{lead['id']}", now))
        total = db.execute(  # a special request is not an objection
            "SELECT COUNT(*) FROM objections WHERE lead_id = ? AND type != 'special_request'",
            (lead["id"],)).fetchone()[0]
        paid = db.execute(
            "SELECT 1 FROM payments WHERE lead_id = ? AND status = 'paid'", (lead["id"],)).fetchone()
        if total >= OBJECTIONS_BEFORE_ESCALATION and not paid and once(
                db, f"objections:{lead['id']}", "escalation", lead["id"], None, now):
            escalations.append(escalate(
                db, lead, "repeated_objections", f"raised {total} objections and has not paid",
                {"count": total}, f"objections:{lead['id']}", now))
        log_event(db, "log_objection", {"lead_id": lead["id"], "type": kind, "angry": angry}, now)
    return escalations


@router.post("/request_discount", name="request_discount")
def request_discount(body: DiscountRequest, db: Db, now: Now) -> dict:
    number = normalize(body.phone)
    if body.percent <= get_settings().discount_cap_percent:
        link = create_link_for_hold(db, number, now, body.percent)
        log_event(db, "request_discount",
                  {"percent": body.percent, "outcome": "approved",
                   "applied_percent": link.get("discount_percent", 0)}, now)
        messenger.deliver(db, now)
        return {"status": "approved", **link}

    db.execute("BEGIN IMMEDIATE")
    with db:
        hold = db.execute(
            "SELECT s.slot, s.tier, l.id, l.phone FROM seats s JOIN leads l ON l.id = s.lead_id "
            "WHERE l.phone = ? AND s.status = 'held' AND s.hold_expires_at > ?",
            (number, stamp(now)),
        ).fetchone()
        if hold is None:
            raise HTTPException(status_code=404, detail="No active hold for this phone")
        escalation_id = escalate(
            db, hold, "discount", f"asks for {body.percent}% off ({slot_name(db, hold['slot'])})",
            {"percent": body.percent, "slot": hold["slot"], "tier": hold["tier"]},
            f"discount:{hold['id']}", now)
        payload = db.execute(
            "SELECT payload FROM escalations WHERE id = ?", (escalation_id,)).fetchone()[0]
        log_event(db, "request_discount",
                  {"percent": body.percent, "outcome": "escalated", "escalation_id": escalation_id}, now)
    messenger.deliver(db, now)
    return {"status": "pending_owner_approval", "escalation_id": escalation_id,
            "percent": json.loads(payload)["percent"]}


def _send_approved_discount(db: sqlite3.Connection, escalation: sqlite3.Row, now: datetime) -> str:
    """Give the lead the approved price, holding a seat again if theirs has gone."""
    lead = db.execute("SELECT * FROM leads WHERE id = ?", (escalation["lead_id"],)).fetchone()
    asked = json.loads(escalation["payload"])
    held = db.execute(
        "SELECT 1 FROM seats WHERE lead_id = ? AND status = 'held' AND hold_expires_at > ?",
        (lead["id"], stamp(now)),
    ).fetchone()
    if not held:
        if db.execute("SELECT 1 FROM payments WHERE lead_id = ? AND status = 'paid' AND paid_at >= ?",
                      (lead["id"], escalation["created_at"])).fetchone():
            return "already_paid"
        if hold_seat(db, lead["phone"], asked["slot"], asked["tier"], now,
                     notify=False)["status"] == "sold_out":
            messenger.send(db, lead, "sold_out", {"slot": asked["slot"]}, now)
            return "sold_out"
    link = create_link_for_hold(db, lead["phone"], now, asked["percent"], owner_approved=True)
    messenger.send(db, lead, "discount_approved", {
        "percent": link.get("discount_percent", 0), "amount": money(link["amount_paise"]),
        "minutes": LINK_HOLD_MINUTES, "url": link["short_url"],
    }, now)
    return "link_sent"


@router.post("/owner_reply", name="owner_reply")
def owner_reply(body: OwnerReply, db: Db, now: Now) -> dict:
    owner = digits(get_settings().owner_phone)
    if not owner or digits(body.from_phone) != owner:
        raise HTTPException(status_code=403, detail="Only the owner can approve or reject")
    command = OWNER_COMMAND.fullmatch(body.text)
    if not command:
        raise HTTPException(status_code=422, detail="Reply APPROVE <id> or REJECT <id>")
    decision = "approved" if command[1].lower() == "approve" else "rejected"
    escalation_id = int(command[2])

    db.execute("BEGIN IMMEDIATE")
    with db:
        rows = db.execute(
            "UPDATE escalations SET status = ?, decided_at = ? WHERE id = ? AND status = 'pending' "
            "RETURNING *",
            (decision, stamp(now), escalation_id),
        ).fetchall()
        if not rows:
            old = db.execute("SELECT status FROM escalations WHERE id = ?", (escalation_id,)).fetchone()
            if old is None:
                raise HTTPException(status_code=404, detail="No such escalation")
            log_event(db, "owner_reply",
                      {"escalation_id": escalation_id, "outcome": "already_decided"}, now)
            return {"status": "already_decided", "decision": old["status"]}
        escalation = rows[0]
        if decision == "rejected" and escalation["reason"] == "discount":
            lead = db.execute("SELECT * FROM leads WHERE id = ?", (escalation["lead_id"],)).fetchone()
            messenger.queue(db, lead, "discount_rejected", {}, now)
        if escalation["reason"] == "special_request":
            lead = db.execute("SELECT * FROM leads WHERE id = ?", (escalation["lead_id"],)).fetchone()
            messenger.queue(db, lead, f"special_{'approved' if decision == 'approved' else 'rejected'}",
                            {}, now)
        log_event(db, "owner_reply", {"escalation_id": escalation_id, "outcome": decision}, now)
    messenger.deliver(db, now)

    result = {"status": decision, "escalation_id": escalation_id}
    if decision == "approved" and escalation["reason"] == "discount":
        try:
            result["lead_update"] = _send_approved_discount(db, escalation, now)
        except Exception:
            # Reopen, so the owner can approve again once the cause is fixed.
            db.execute("UPDATE escalations SET status = 'pending', decided_at = NULL WHERE id = ?",
                       (escalation_id,))
            log_event(db, "owner_reply", {"escalation_id": escalation_id, "outcome": "reopened"}, now)
            raise
    return result


class StatusRequest(BaseModel):
    phone: str


def _lead_status(db: sqlite3.Connection, phone: str, now: datetime) -> dict:
    number = normalize(phone)
    lead = db.execute("SELECT * FROM leads WHERE phone = ?", (number,)).fetchone()
    if lead is None:
        log_event(db, "lead_status", {"lead_id": None}, now)
        return {"stage": "new", "language": "hinglish", "seat": None, "minutes_left": None,
                "payment": None, "open_escalations": []}

    current = stamp(now)
    # An unpaid-for seat that is still held comes before one already bought.
    seat = db.execute(
        "SELECT slot, seat_no, tier, status, hold_expires_at FROM seats WHERE lead_id = ? "
        "AND (status = 'sold' OR (status = 'held' AND hold_expires_at > ?)) "
        "ORDER BY status, id LIMIT 1",
        (lead["id"], current),
    ).fetchone()
    payment = db.execute(
        "SELECT status, amount_paise, short_url FROM payments WHERE lead_id = ? "
        "AND status != 'superseded' AND link_sent_at IS NOT NULL ORDER BY id DESC LIMIT 1",
        (lead["id"],),
    ).fetchone()

    minutes_left = None
    if seat and seat["status"] == "sold":
        stage = "paid"
    elif seat:
        minutes_left = int((parse(seat["hold_expires_at"]) - now).total_seconds() // 60)
        stage = "link_sent" if payment and payment["status"] == "created" else "held"
    else:
        stage = "new" if lead["status"] == "new" else "released"

    open_escalations = db.execute(
        "SELECT id, reason FROM escalations WHERE lead_id = ? AND status = 'pending' ORDER BY id",
        (lead["id"],),
    ).fetchall()
    log_event(db, "lead_status", {"lead_id": lead["id"], "stage": stage}, now)
    return {
        "stage": stage,
        "language": lead["lang"],
        "seat": {**{k: seat[k] for k in ("slot", "seat_no", "tier", "status")},
                 "slot_name": slot_name(db, seat["slot"])} if seat else None,
        "minutes_left": minutes_left,
        "payment": dict(payment) if payment else None,
        "open_escalations": [dict(row) for row in open_escalations],
    }


@router.get("/lead_status", name="lead_status")
def get_lead_status(phone: str, db: Db, now: Now) -> dict:
    return _lead_status(db, phone, now)


@router.post("/lead_status", name="lead_status")
def post_lead_status(body: StatusRequest, db: Db, now: Now) -> dict:
    return _lead_status(db, body.phone, now)
