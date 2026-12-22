"""SQLite access: one connection per request."""
import json
import sqlite3
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from brain.clock import get_now, stamp
from brain.config import ROOT, get_settings

SCHEMA = ROOT / "db" / "schema.sql"
# Columns added after a table first shipped; init_db adds any that are missing.
ADDED_COLUMNS = {
    "leads": {
        "status": "TEXT NOT NULL DEFAULT 'new'",
        "lang": "TEXT NOT NULL DEFAULT 'hinglish'",
    },
    "seats": {"tier": "TEXT", "hold_ref": "TEXT"},
    "slot_names": {"tier": "TEXT"},
    "payments": {
        "reference_id": "TEXT",
        "payment_link_id": "TEXT",
        "short_url": "TEXT",
        "tier": "TEXT",
        "hold_expires_at": "TEXT",
        "hold_ref": "TEXT",
        "link_sent_at": "TEXT",
        "paid_at": "TEXT",
        "discount_percent": "INTEGER NOT NULL DEFAULT 0",
    },
}


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    # isolation_level=None: autocommit, so transactions (BEGIN IMMEDIATE) are explicit.
    # check_same_thread=False: FastAPI may open and use a connection on different threads.
    conn = sqlite3.connect(
        path or get_settings().db_path,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def get_db() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    for table, columns in ADDED_COLUMNS.items():
        existing = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
        for column, definition in columns.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    # Here rather than in schema.sql: the column may only just have been added.
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS payments_reference_id ON payments (reference_id)"
    )


def slot_name(conn: sqlite3.Connection, slot: str) -> str:
    """What people call this slot; the id itself if it has no name."""
    row = conn.execute("SELECT name FROM slot_names WHERE slot = ?", (slot,)).fetchone()
    return row[0] if row else slot


def slot_tier(conn: sqlite3.Connection, slot: str) -> str | None:
    """The booking advance set for this window, if any."""
    row = conn.execute("SELECT tier FROM slot_names WHERE slot = ?", (slot,)).fetchone()
    return row[0] if row else None


def log_event(
    conn: sqlite3.Connection, action: str, payload: dict | None = None, now: datetime | None = None
) -> None:
    conn.execute(
        "INSERT INTO events (action, payload, created_at) VALUES (?, ?, ?)",
        (action, json.dumps(payload or {}), stamp(now or get_now())),
    )
