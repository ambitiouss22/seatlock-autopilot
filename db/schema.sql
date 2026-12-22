CREATE TABLE IF NOT EXISTS leads (
    id         INTEGER PRIMARY KEY,
    phone      TEXT NOT NULL UNIQUE,
    name       TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS seats (
    id              INTEGER PRIMARY KEY,
    slot            TEXT NOT NULL,
    seat_no         INTEGER NOT NULL,
    status          TEXT NOT NULL DEFAULT 'free' CHECK (status IN ('free', 'held', 'sold')),
    lead_id         INTEGER REFERENCES leads(id),
    hold_expires_at TEXT,
    tier            TEXT,
    UNIQUE (slot, seat_no)
);

-- What people are shown; the slot id in seats stays what the tools use.
CREATE TABLE IF NOT EXISTS slot_names (
    slot TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    id                  INTEGER PRIMARY KEY,
    lead_id             INTEGER NOT NULL REFERENCES leads(id),
    seat_id             INTEGER NOT NULL REFERENCES seats(id),
    amount_paise        INTEGER NOT NULL CHECK (amount_paise > 0),
    status              TEXT NOT NULL DEFAULT 'created',
    razorpay_order_id   TEXT,
    razorpay_payment_id TEXT UNIQUE,
    razorpay_event_id   TEXT UNIQUE,
    reference_id        TEXT,
    payment_link_id     TEXT,
    short_url           TEXT,
    tier                TEXT,
    hold_expires_at     TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY,
    action     TEXT NOT NULL,
    payload    TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS price_tiers (
    tier         TEXT PRIMARY KEY,
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0)
);

CREATE TABLE IF NOT EXISTS outbox (
    id         INTEGER PRIMARY KEY,
    lead_id    INTEGER REFERENCES leads(id), -- empty for messages to the owner
    to_phone   TEXT NOT NULL,
    template   TEXT NOT NULL,
    lang       TEXT NOT NULL,
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sent_at    TEXT,
    status     TEXT NOT NULL DEFAULT 'queued'
);

-- One row per thing that must happen only once.
CREATE TABLE IF NOT EXISTS actions (
    key        TEXT PRIMARY KEY,
    kind       TEXT NOT NULL,
    lead_id    INTEGER REFERENCES leads(id),
    hold_ref   TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS objections (
    id         INTEGER PRIMARY KEY,
    lead_id    INTEGER NOT NULL REFERENCES leads(id),
    type       TEXT NOT NULL,
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS escalations (
    id         INTEGER PRIMARY KEY,
    lead_id    INTEGER NOT NULL REFERENCES leads(id),
    reason     TEXT NOT NULL,
    payload    TEXT NOT NULL DEFAULT '{}',
    status     TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    created_at TEXT NOT NULL,
    decided_at TEXT,
    dedupe_key TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS escalations_pending ON escalations (dedupe_key) WHERE status = 'pending';
