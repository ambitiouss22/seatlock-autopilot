"""One plain-English sentence per event, for the dashboard."""
import sqlite3

from brain.db import slot_name
from brain.templates import money

MESSAGES = {
    "seat_held": "chair held",
    "payment_nudge": "payment reminder",
    "last_call": "last call",
    "seat_released": "chair released",
    "seat_confirmed": "booking confirmed",
    "owner_approval_request": "approval request",
    "discount_approved": "reduced advance",
    "discount_rejected": "advance unchanged",
    "special_approved": "special request approved",
    "special_rejected": "special request declined",
    "sold_out": "sold out",
}
REASONS = {
    "discount": "a bigger discount",
    "repeated_objections": "repeated objections",
    "angry": "an angry lead",
    "refund": "a refund request",
    "needs_refund": "a refund due",
    "special_request": "a special request",
}
LANGUAGES = {"en": "English", "hi": "Hindi", "hinglish": "Hinglish"}
REJECTED = {
    "check_availability": "Availability check",
    "hold_seat": "Chair hold",
    "set_language": "Language change",
    "create_payment_link": "Payment link request",
    "log_objection": "Objection log",
    "request_discount": "Discount request",
    "owner_reply": "Owner reply",
    "lead_status": "Status check",
    "razorpay_webhook": "Payment webhook",
    "admin_tick": "Timer run",
    "stats": "Dashboard data request",
    "dashboard": "Dashboard sign-in",
}


def _words(name: str) -> str:
    return str(name).replace("_", " ")


def describe_escalation(conn: sqlite3.Connection, reason: str, payload: dict, phone: str) -> str:
    """One pending escalation, as the owner would say it."""
    who = f"•••{phone[-4:]}"
    match reason:
        case "angry":
            return f"Angry lead {who} - owner reply needed"
        case "needs_refund":
            paid = conn.execute("SELECT amount_paise FROM payments WHERE id = ?",
                                (payload.get("payment_id"),)).fetchone()
            return f"Refund needed: {money(paid[0]) if paid else 'payment'} to {who}"
        case "repeated_objections":
            return f"{payload.get('count')} objections, no payment: {who}"
        case "discount":
            return f"Lead {who} asks for {payload.get('percent')}% off the advance - owner reply needed"
        case "special_request":
            return f"Special request from {who} - owner reply needed"
        case _:
            return f"Lead {who}: {_words(reason)} - owner reply needed"


def describe(conn: sqlite3.Connection, action: str, payload: dict) -> str:
    """Events hold ids, so the lead, amount and seat are looked up here."""

    def row(sql: str, key):
        return conn.execute(sql, (key,)).fetchone() if key is not None else None

    payment = row("SELECT lead_id, seat_id, amount_paise FROM payments WHERE id = ?",
                  payload.get("payment_id"))
    escalation = row("SELECT lead_id, reason FROM escalations WHERE id = ?",
                     payload.get("escalation_id"))
    message = row("SELECT lead_id, to_phone FROM outbox WHERE id = ?", payload.get("outbox_id"))
    lead_id = payload.get("lead_id")
    for source in (payment, escalation, message):
        if lead_id is None and source:
            lead_id = source["lead_id"]
    found = row("SELECT phone FROM leads WHERE id = ?", lead_id)
    who = f"Lead •••{found['phone'][-4:]}" if found else "A lead"

    seat_id = payload.get("seat_id") or (payment and payment["seat_id"])
    seat = row("SELECT slot, seat_no FROM seats WHERE id = ?", seat_id)
    seat_name = f"Chair {seat['seat_no']}" if seat else "A chair"
    slot = f" ({slot_name(conn, seat['slot'])})" if seat else ""
    amount = money(payment["amount_paise"]) if payment else "a payment"
    number = payload.get("escalation_id")
    outcome = payload.get("outcome")
    asked = slot_name(conn, payload["slot"]) if "slot" in payload else None

    if outcome == "rejected" and "status" in payload:
        return f"{REJECTED.get(action, _words(action))} refused (error {payload['status']})"

    match action:
        case "seed":
            return "Chairs and booking advances set up"
        case "check_availability":
            free = ", ".join(f"{slot_name(conn, s['slot'])}: {s['free']}" for s in payload.get("slots", []))
            return f"Availability checked - free chairs {free}"
        case "hold_seat":
            if payload.get("status") == "sold_out":
                return f"{who} found {asked} sold out"
            verb = "already holds" if payload.get("status") == "already_held" else "is holding"
            return f"{who} {verb} chair {payload.get('seat_no')} ({asked})"
        case "set_language":
            return f"{who} chose {LANGUAGES.get(payload.get('lang'), payload.get('lang'))}"
        case "create_payment_link":
            if payload.get("reused"):
                return f"{who} was given the same {amount} payment link again"
            off = payload.get("discount_percent")
            return f"Payment link for {amount} created for {who}" + (f" ({off}% off)" if off else "")
        case "link_prepared":
            return f"Payment link prepared for {who}"
        case "link_precreate_failed":
            return "Could not prepare a payment link early"
        case "payment_link_failed":
            return f"Could not create a payment link for {seat_name.lower()}{slot}"
        case "cancel_link_failed":
            return "Could not cancel an old payment link"
        case "payment_nudge":
            return f"Reminded {who} to pay - {payload.get('minutes_left')} min left"
        case "last_call":
            return f"Last call to {who} - {payload.get('minutes_left')} min left"
        case "seat_released":
            return f"{seat_name} released - hold expired{slot}"
        case "seat_confirmed":
            return f"{seat_name} confirmed for {who}{slot}"
        case "razorpay_webhook":
            match outcome:
                case "paid":
                    return f"{who} paid {amount}"
                case "needs_refund":
                    return f"{who} paid {amount} after the chair was taken - refund needed"
                case "duplicate":
                    return "Repeated payment notice ignored"
                case "already_processed":
                    return "Payment notice ignored - already handled"
                case "amount_mismatch":
                    return f"Payment from {who} did not match {amount} - not applied"
                case "unknown_link":
                    return "Payment notice for an unknown link ignored"
                case _:
                    return "Other payment notice ignored"
        case "log_objection":
            angry = " and is angry" if payload.get("angry") else ""
            if payload.get("type") == "special_request":
                return f"{who} made a special request{angry}"
            return f"{who} raised a {payload.get('type')} objection{angry}"
        case "request_discount":
            percent = payload.get("percent")
            if outcome == "escalated":
                return f"{who} asked for {percent}% off - sent to owner (#{number})"
            return f"A {percent}% discount request was approved automatically"
        case "escalation_created":
            reason = payload.get("reason")
            return f"Owner asked about {REASONS.get(reason, _words(reason))} - {who} (#{number})"
        case "owner_not_configured":
            return f"No owner phone set - nobody was told about #{number}"
        case "owner_reply":
            verbs = {"approved": "Owner approved", "rejected": "Owner rejected",
                     "already_decided": "Owner replied again to",
                     "reopened": "Approval failed, reopened"}
            return f"{verbs.get(outcome, 'Owner replied to')} request #{number} from {who}"
        case "lead_status":
            stage = payload.get("stage")
            return f"Checked status of {who}" + (f" - {_words(stage)}" if stage else "")
        case "message_sent" | "message_failed":
            template = payload.get("template")
            kind = MESSAGES.get(template, _words(template))
            to = "the owner" if message and message["lead_id"] is None else who
            if action == "message_failed":
                return f"Could not send the {kind} message to {to}"
            return f"Sent the {kind} message to {to}"
        case "kipps_synced":
            return f"Synced {who} to Kipps Contacts ({payload.get('booking_status')})"
        case "kipps_sync_refused":
            return f"Kipps Contacts sync refused ({payload.get('code')})"
        case "kipps_sync_failed":
            return "Kipps Contacts sync failed"
        case "tick":
            labels = (("released", "chairs released"), ("nudges", "reminders"),
                      ("last_calls", "last calls"), ("confirmed", "confirmations"))
            done = ", ".join(f"{label}: {payload[key]}" for key, label in labels if payload.get(key))
            return f"Timers ran - {done}"
        case _:
            return _words(action).capitalize()
