"""Create the schema and seed appointment windows, chairs and booking advances. Safe to rerun.

In the database a window is a "slot" and a chair is a "seat".
"""
import sqlite3

from brain.db import connect, init_db, log_event

# id: (name shown to people, booking advance). The ids are what the tools use; keep them stable.
WEEKEND_SLOTS = {
    "slot-1": ("Sat 11:00 AM", "peak"),
    "slot-2": ("Sat 4:00 PM", "off-peak"),
    "slot-3": ("Sun 11:00 AM", "peak"),
}
WEEKDAY_TIMES = (("1100", "11:00 AM"), ("1400", "2:00 PM"), ("1700", "5:00 PM"), ("1900", "7:00 PM"))
SLOTS = WEEKEND_SLOTS | {
    f"slot-{day.lower()}-{key}": (f"{day} {time}", "off-peak")
    for day in ("Mon", "Tue", "Wed", "Thu", "Fri")
    for key, time in WEEKDAY_TIMES
}
CHAIRS_PER_SLOT = 6
PRICE_TIERS = {"off-peak": 29900, "peak": 49900}  # booking advance, in paise


def add_window(conn: sqlite3.Connection, slot: str, name: str, tier: str,
               chairs: int = CHAIRS_PER_SLOT) -> int:
    """Add an appointment window and its chairs, or update its name and tier. Returns chairs added."""
    conn.execute(
        "INSERT INTO slot_names (slot, name, tier) VALUES (?, ?, ?) "
        "ON CONFLICT (slot) DO UPDATE SET name = excluded.name, tier = excluded.tier",
        (slot, name, tier),
    )
    return conn.executemany(
        "INSERT OR IGNORE INTO seats (slot, seat_no) VALUES (?, ?)",
        [(slot, n) for n in range(1, chairs + 1)],
    ).rowcount


def seed(conn: sqlite3.Connection) -> None:
    init_db(conn)
    conn.execute("BEGIN IMMEDIATE")
    with conn:  # commits, or rolls back on error
        seats = sum(add_window(conn, slot, name, tier) for slot, (name, tier) in SLOTS.items())
        tiers = conn.executemany(
            "INSERT OR IGNORE INTO price_tiers (tier, amount_paise) VALUES (?, ?)",
            PRICE_TIERS.items(),
        ).rowcount
        log_event(conn, "seed", {"seats_added": seats, "tiers_added": tiers})


if __name__ == "__main__":
    conn = connect()
    try:
        seed(conn)
        total = conn.execute("SELECT COUNT(*) FROM seats").fetchone()[0]
        print(f"Seeded: {total} chairs")
    finally:
        conn.close()
