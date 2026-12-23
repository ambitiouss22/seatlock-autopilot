"""Tools called by the WhatsApp agent: check availability, hold a chair, send a payment link.

The tool names and fields say "seat" and "slot"; to people they are a chair and an appointment window.
"""
import asyncio
import hmac
import sqlite3
import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from brain import kipps_contacts, messenger
from brain.clock import get_now, iso, stamp
from brain.config import get_settings
from brain.db import connect, get_db, log_event, slot_name, slot_tier
from brain.lifecycle import release_expired
from brain.payments import create_link_for_hold, precreate_link
from brain.phone import normalize
from brain.templates import money
from brain.windows import day_index, window_order

# Razorpay needs a link to expire at least 15 minutes ahead, and it is made as soon as a seat is held.
HOLD_MINUTES = 16
# Links being prepared. Holding the tasks here stops them being garbage-collected.
PRECREATING: set[asyncio.Task] = set()

# Tier names that earlier callers send. Still accepted; the window decides the tier.
OLD_TIERS = ("early", "regular")

# A seat can be claimed if it is free, or held and the hold has run out.
CLAIMABLE = "(status = 'free' OR (status = 'held' AND hold_expires_at <= ?))"
SEAT_COLUMNS = "slot, seat_no, tier, hold_expires_at"

Db = Annotated[sqlite3.Connection, Depends(get_db)]
Now = Annotated[datetime, Depends(get_now)]


class LoggedRoute(APIRoute):
    """Log rejected calls. Successful calls are logged by the handler itself."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def logged(request: Request):
            try:
                return await handler(request)
            except Exception as exc:
                if isinstance(exc, HTTPException):
                    status = exc.status_code
                elif isinstance(exc, RequestValidationError):
                    status = 422
                else:
                    status = 500
                clock = request.app.dependency_overrides.get(get_now, get_now)
                conn = connect()
                try:
                    log_event(conn, self.name, {"outcome": "rejected", "status": status}, clock())
                finally:
                    conn.close()
                raise

        return logged


def require_tool_key(x_tool_key: Annotated[str, Header()] = "") -> None:
    expected = get_settings().tool_key
    # An unset TOOL_KEY rejects everything.
    if not expected or not hmac.compare_digest(x_tool_key.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Tool-Key")


router = APIRouter(
    prefix="/tools",
    route_class=LoggedRoute,
    dependencies=[Depends(require_tool_key)],
)


class AvailabilityRequest(BaseModel):
    day: str | None = None


class HoldRequest(BaseModel):
    phone: str
    slot: str = Field(min_length=1)
    tier: str = Field(min_length=1)


def ensure_lead(conn: sqlite3.Connection, phone: str) -> sqlite3.Row:
    conn.execute("INSERT OR IGNORE INTO leads (phone) VALUES (?)", (phone,))
    return conn.execute("SELECT * FROM leads WHERE phone = ?", (phone,)).fetchone()


def hold_seat(
    conn: sqlite3.Connection,
    phone: str,
    slot: str,
    tier: str,
    now: datetime | None = None,
    notify: bool = True,
) -> dict:
    """Hold one seat for this lead, or return the one they already hold."""
    digits = normalize(phone)
    now = now or get_now()
    current = stamp(now)

    conn.execute("BEGIN IMMEDIATE")
    with conn:  # commits, or rolls back on error
        if not conn.execute("SELECT 1 FROM seats WHERE slot = ?", (slot,)).fetchone():
            raise HTTPException(status_code=404, detail="Unknown slot")
        # The window sets the advance, so a caller cannot get a peak window at the off-peak price.
        price = slot_tier(conn, slot) or tier
        known = {row[0] for row in conn.execute("SELECT tier FROM price_tiers")}
        if tier not in known and tier not in OLD_TIERS or price not in known:
            raise HTTPException(status_code=422, detail="Unknown tier")
        release_expired(conn, now)  # so a reclaimed seat's old holder is told

        lead = ensure_lead(conn, digits)
        lead_id = lead["id"]

        status = "already_held"
        seat = conn.execute(
            f"SELECT {SEAT_COLUMNS} FROM seats WHERE lead_id = ? "
            "AND status = 'held' AND hold_expires_at > ?",
            (lead_id, current),
        ).fetchone()

        if seat is None:
            status = "held"
            hold_ref = uuid.uuid4().hex
            rows = conn.execute(
                "UPDATE seats SET status = 'held', lead_id = ?, tier = ?, "
                "hold_expires_at = ?, hold_ref = ? "
                "WHERE rowid = (SELECT rowid FROM seats "
                f"WHERE slot = ? AND {CLAIMABLE} ORDER BY seat_no LIMIT 1) "
                f"RETURNING {SEAT_COLUMNS}",
                (lead_id, price, stamp(now + timedelta(minutes=HOLD_MINUTES)), hold_ref, slot, current),
            ).fetchall()
            seat = rows[0] if rows else None

        if seat is None:
            result = {"status": "sold_out", "slot": slot, "slot_name": slot_name(conn, slot)}
        else:
            amount = conn.execute(
                "SELECT amount_paise FROM price_tiers WHERE tier = ?", (seat["tier"],)
            ).fetchone()[0]
            result = {
                "status": status,
                "slot": seat["slot"],
                "slot_name": slot_name(conn, seat["slot"]),
                "seat_no": seat["seat_no"],
                "tier": seat["tier"],
                "amount_paise": amount,
                "hold_expires_at": iso(seat["hold_expires_at"]),
            }
            if status == "held":
                conn.execute("UPDATE leads SET status = 'held' WHERE id = ? AND status != 'paid'", (lead_id,))
                conn.execute(
                    "INSERT INTO actions (key, kind, lead_id, hold_ref, created_at) VALUES (?, 'hold', ?, ?, ?)",
                    (f"hold:{hold_ref}", lead_id, hold_ref, current),
                )
                if notify:
                    messenger.queue(conn, lead, "seat_held", {
                        "seat_no": seat["seat_no"], "slot": slot,
                        "amount": money(amount), "minutes": HOLD_MINUTES,
                    }, now)
        log_event(conn, "hold_seat", {"lead_id": lead_id, "requested_tier": tier, **result}, now)
    messenger.deliver(conn, now)
    if result["status"] == "held":
        kipps_contacts.notify(conn, "held", now, lead_id=lead_id)
    return result


@router.post("/check_availability", name="check_availability")
def check_availability(db: Db, now: Now, body: AvailabilityRequest | None = None) -> dict:
    wanted = None
    if body and body.day and body.day.strip():
        wanted = day_index(body.day)
        if wanted is None:
            raise HTTPException(status_code=422, detail="Unknown day")
    rows = db.execute(
        f"SELECT slot, SUM({CLAIMABLE}) AS free FROM seats GROUP BY slot ORDER BY slot",
        (stamp(now),),
    ).fetchall()
    advances = dict(db.execute("SELECT tier, amount_paise FROM price_tiers").fetchall())
    slots = []
    for row in rows:
        slot = {**dict(row), "slot_name": slot_name(db, row["slot"])}
        tier = slot_tier(db, row["slot"])
        if tier in advances:  # so the agent can quote the advance before holding
            slot |= {"tier": tier, "amount_paise": advances[tier]}
        slots.append(slot)
    slots.sort(key=lambda s: window_order(s["slot_name"]))
    if wanted is not None:
        slots = [s for s in slots if day_index(s["slot_name"]) == wanted]
    result = {"slots": slots}
    log_event(db, "check_availability", result, now)
    return result


@router.post("/hold_seat", name="hold_seat")
async def hold_seat_route(body: HoldRequest, db: Db, now: Now) -> dict:
    result = await run_in_threadpool(hold_seat, db, body.phone, body.slot, body.tier, now)
    # Only for a new hold: preparing a link again could extend an old one.
    if result["status"] == "held" and get_settings().precreate_links:
        task = asyncio.create_task(asyncio.to_thread(precreate_link, body.phone, now))
        PRECREATING.add(task)
        task.add_done_callback(PRECREATING.discard)
    return result


class LanguageRequest(BaseModel):
    phone: str
    lang: Literal["en", "hi", "hinglish"]


@router.post("/set_language", name="set_language")
def set_language(body: LanguageRequest, db: Db, now: Now) -> dict:
    digits = normalize(body.phone)
    db.execute("BEGIN IMMEDIATE")
    with db:
        lead = ensure_lead(db, digits)
        db.execute("UPDATE leads SET lang = ? WHERE id = ?", (body.lang, lead["id"]))
        log_event(db, "set_language", {"lead_id": lead["id"], "lang": body.lang}, now)
    return {"status": "ok", "lang": body.lang}


class PhoneRequest(BaseModel):
    phone: str


@router.post("/create_payment_link", name="create_payment_link")
def create_payment_link_route(body: PhoneRequest, db: Db, now: Now) -> dict:
    return create_link_for_hold(db, body.phone, now)
