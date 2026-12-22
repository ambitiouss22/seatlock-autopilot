"""Fill a demo database with the 30-persona salon simulation, spread over the last 2 days.

Writes to DB_PATH, or demo.db in the project folder. Never writes to seatlock.db.
"""
import argparse
import os
import random
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# Read before any brain import loads .env: only a DB_PATH set on purpose counts.
REQUESTED = os.environ.get("DB_PATH")

from brain import kipps_contacts
from brain.clock import get_now, stamp
from brain.db import connect
from scripts.sim import Sim, simulation
from scripts.simulate_personas import run

SPAN = timedelta(hours=48)
QUIET = timedelta(hours=41)  # shared out between scenarios; the rest is the simulation's own waits
SCENARIOS = 26  # how many times run() calls gap
# (phone, slot, has a payment link)
LIVE_HOLDS = (
    ("918000000101", "slot-1", True),
    ("918000000102", "slot-2", True),
    ("918000000103", "slot-2", False),
    ("918000000104", "slot-3", False),
)


def is_real_database(path: Path) -> bool:
    real = ROOT / "seatlock.db"
    if path.name.lower() == real.name:
        return True
    return path.exists() and real.exists() and path.samefile(real)


def load(path: Path, force: bool = False) -> None:
    kipps_contacts.disable()  # hard off switch: demo data never syncs to Kipps Contacts
    path = path.resolve()
    if is_real_database(path):
        sys.exit(f"Refusing to write demo data to {path}")
    if path.exists():
        if not force:
            sys.exit(f"{path} already exists. Pass --force to replace it.")
        try:
            for suffix in ("", "-wal", "-shm"):
                Path(f"{path}{suffix}").unlink(missing_ok=True)
        except PermissionError:
            sys.exit(f"{path} is in use. Stop the server that is reading it and try again.")

    now = get_now().replace(microsecond=0)
    pick = random.Random(30)  # the same spacing on every load
    weights = [pick.uniform(0.3, 1.7) for _ in range(SCENARIOS)]
    steps = iter([QUIET * (weight / sum(weights)) for weight in weights])

    with simulation(str(path)) as sim:
        start = sim.clock.now = now - SPAN

        def gap() -> None:
            sim.clock.now += timedelta(seconds=int(next(steps, timedelta()).total_seconds()))

        run(sim, gap)
        assert sim.clock.now <= now, "the simulation ran past the present"
        backdate(sim, stamp(start))
        sim.clock.now = now
        hold_live(sim)


def backdate(sim: Sim, start: str) -> None:
    """Give the rows stamped by SQLite's own clock the simulated time instead."""
    conn = connect(sim.db_path)
    try:
        conn.execute("UPDATE events SET created_at = ? WHERE action = 'seed'", (start,))
        conn.execute(
            "UPDATE leads SET created_at = COALESCE((SELECT MIN(created_at) FROM events "
            "WHERE json_extract(events.payload, '$.lead_id') = leads.id), ?)", (start,))
    finally:
        conn.close()


def hold_live(sim: Sim) -> None:
    """Holds that are still running, so the dashboard shows held chairs."""
    for phone, slot, has_link in LIVE_HOLDS:
        assert sim.hold(phone, slot)["status"] == "held"
        if has_link:
            sim.link(phone)
    # Two requests the owner has not answered yet, so "Pending escalations" is not empty.
    asked = sim.tool("request_discount", phone="918000000103", percent=30)
    assert asked["status"] == "pending_owner_approval"
    special = sim.tool("log_objection", phone="918000000104", type="special_request",
                       text="Bridal trial and makeup for 4 bridesmaids, possible?")
    assert special["escalation_ids"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="replace an existing demo database")
    args = parser.parse_args()

    path = Path(REQUESTED) if REQUESTED else ROOT / "demo.db"
    load(path, args.force)
    print(f"Demo data written to {path.resolve()}")
    print("Held chairs expire in about 16 minutes; run again with --force to refresh them.")


if __name__ == "__main__":
    main()
