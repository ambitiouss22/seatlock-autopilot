"""Keep Kipps Contacts in step with SeatLock leads, through a Kipps Workflow Campaign webhook.

POST KIPPS_WEBHOOK_URL with `Authorization: Api-Key <KIPPS_WEBHOOK_KEY>`. Kipps matches contacts on
phone, so repeats update the same contact. Every custom field is Text, so every value is a string.

Best effort by design: nothing here may slow down or break a sale. Without both settings it does
nothing. It never raises, and never logs the key or the URL.
"""
import asyncio
import logging
import os
import sqlite3
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import datetime

import httpx

from brain.config import get_settings
from brain.db import connect, log_event, slot_name
from brain.phone import digits

# httpx logs every request URL at INFO, and the webhook URL is a secret.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

STATUSES = ("held", "link_sent", "nudged", "paid", "released", "needs_owner", "refund_due")
TIMEOUT_SECONDS = 5
# Tests set this to an httpx.MockTransport. None means the real network.
TRANSPORT: httpx.AsyncBaseTransport | None = None

# One worker, so updates for a lead reach Kipps in the order they happened.
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kipps-contacts")
_pending: set[Future] = set()


# A hard off switch for the simulators and the demo loader: once set, no setting or .env value can
# turn the sync back on in this process.
_disabled = False


def disable() -> None:
    global _disabled
    _disabled = True


def enabled() -> bool:
    if _disabled:
        return False
    settings = get_settings()
    return bool(settings.kipps_webhook_url and settings.kipps_webhook_key)


def build_payload(lead, status: str, extra: dict | None = None) -> dict:
    """The JSON body. Only phone is required by Kipps; every other value is a string."""
    lead = dict(lead)
    first = (lead.get("name") or "").strip().split(" ")[0]
    payload = {
        "phone": "+" + digits(str(lead["phone"])),
        "first_name": first or "Guest",
        "slot": "",
        "booking_status": status,
        "advance_paid": "0",
        "language": str(lead.get("lang") or "hinglish"),
    }
    for key, value in (extra or {}).items():
        if key != "phone" and value is not None:
            payload[key] = str(value)
    return payload


async def sync_contact(lead, status: str, extra: dict | None = None,
                       now: datetime | None = None) -> bool:
    """Send one lead to Kipps Contacts and log the outcome. True only if Kipps accepted it."""
    try:
        settings = get_settings()
        url, key = settings.kipps_webhook_url, settings.kipps_webhook_key
        if _disabled or not (url and key):
            return False
        lead_id = dict(lead).get("id")
        payload = build_payload(lead, status, extra)
        headers = {"Content-Type": "application/json", "Authorization": f"Api-Key {key}"}
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=TRANSPORT) as client:
                response = await client.post(url, json=payload, headers=headers)
        except Exception as exc:  # the class name only: some messages contain the URL
            await _record("kipps_sync_failed",
                          {"lead_id": lead_id, "booking_status": status,
                           "error": type(exc).__name__}, now)
            return False
        if response.is_success:
            await _record("kipps_synced", {"lead_id": lead_id, "booking_status": status}, now)
            return True
        await _record("kipps_sync_refused",
                      {"lead_id": lead_id, "booking_status": status,
                       "code": response.status_code}, now)
    except Exception:
        pass
    return False


async def _record(action: str, payload: dict, now: datetime | None) -> None:
    def write() -> None:
        conn = connect()
        try:
            log_event(conn, action, payload, now)
        finally:
            conn.close()

    try:
        await asyncio.to_thread(write)
    except Exception:
        pass


def _run(lead: dict, status: str, extra: dict, now: datetime | None) -> None:
    try:
        asyncio.run(sync_contact(lead, status, extra, now))
    except Exception:
        pass


def snapshot(conn: sqlite3.Connection, lead_id: int | None = None, phone: str | None = None,
             slot: str | None = None) -> tuple[dict, dict]:
    """The lead, plus the slot label and the advance paid so far in rupees (as strings)."""
    if lead_id is not None:
        row = conn.execute("SELECT id, phone, name, lang FROM leads WHERE id = ?", (lead_id,))
    else:
        row = conn.execute("SELECT id, phone, name, lang FROM leads WHERE phone = ?", (phone,))
    lead = dict(row.fetchone())
    if slot is None:
        seat = conn.execute(
            "SELECT slot FROM seats WHERE lead_id = ? AND status IN ('sold', 'held') "
            "ORDER BY status = 'sold' DESC, id DESC LIMIT 1", (lead["id"],)).fetchone()
        slot = seat[0] if seat else None
    paise = conn.execute(
        "SELECT COALESCE(SUM(amount_paise), 0) FROM payments WHERE lead_id = ? AND status = 'paid'",
        (lead["id"],)).fetchone()[0]
    return lead, {"slot": slot_name(conn, slot) if slot else "", "advance_paid": paise // 100}


def notify(conn: sqlite3.Connection, status: str, now: datetime | None = None,
           lead_id: int | None = None, phone: str | None = None, slot: str | None = None) -> None:
    """Queue a sync and return at once. Safe inside a transaction; never raises."""
    if not enabled():
        return
    try:
        lead, extra = snapshot(conn, lead_id, phone, slot)
        future = _pool.submit(_run, lead, status, extra, now)
        _pending.add(future)
        future.add_done_callback(_pending.discard)
    except Exception:
        pass


def wait_idle(timeout: float = 10) -> None:
    """Wait for queued syncs to finish (tests, and a tidy shutdown)."""
    wait(set(_pending), timeout=timeout)


def offline_requested() -> bool:
    """SEATLOCK_OFFLINE=1 (or true) in the process environment."""
    return os.environ.get("SEATLOCK_OFFLINE", "").strip().lower() in ("1", "true")
