"""30 salon leads with different habits, run through the real endpoints on a fake clock.

The personas book weekend windows. The three of them hold 18 chairs, which is fewer than the
personas need, so the simulation opens a second weekend as well.
"""
import argparse
import json
import sys
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from itertools import count
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brain import kipps_contacts
from brain.stats import collect
from brain.db import connect
from db.seed import WEEKEND_SLOTS, add_window
from scripts.sim import ENV, Sim, simulation

LANGS = ("hinglish", "hi", "en")
RACE_SLOT = "slot-race"  # one chair, several buyers
# The same three windows a week later, as slot-4 to slot-6.
NEXT_WEEKEND = {f"slot-{n}": (f"Next {name}", tier)
                for n, (name, tier) in enumerate(WEEKEND_SLOTS.values(), len(WEEKEND_SLOTS) + 1)}


def together(*calls):
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return [future.result() for future in [pool.submit(call) for call in calls]]


def open_window(sim: Sim, *window) -> None:
    conn = connect(sim.db_path)
    try:
        add_window(conn, *window)
    finally:
        conn.close()


def run(sim: Sim, gap: Callable[[], None] = lambda: None) -> list[tuple[str, str, str]]:
    """Play every persona. Returns (persona, phone, language) for each.

    gap is called between scenarios, when no hold is live, so a caller can move the clock on.
    """
    people: list[tuple[str, str, str]] = []
    numbers = count(1)

    def new(kind: str) -> str:
        n = next(numbers)
        phone, lang = f"9180000000{n:02d}", LANGS[n % len(LANGS)]
        sim.tool("set_language", phone=phone, lang=lang)
        people.append((kind, phone, lang))
        return phone

    def buyer(kind: str, slot: str = "slot-1") -> tuple[str, str]:
        phone = new(kind)
        sim.hold(phone, slot)
        return phone, sim.link(phone)

    def walk_in(slot: str = "slot-1") -> None:
        sim.tool("check_availability")  # asks what it costs and what is free
        _, url = buyer("walk-in asking price", slot)
        sim.wait(2)
        assert sim.pay(url) == "paid"

    for slot, (name, tier) in NEXT_WEEKEND.items():
        open_window(sim, slot, name, tier)

    gap()
    walk_in()

    # Asks for a window that does not exist, then books a real one.
    gap()
    phone = new("wrong-slot request")
    refused = sim.client.post("/tools/hold_seat", headers={"X-Tool-Key": ENV["TOOL_KEY"]},
                              json={"phone": phone, "slot": "friday-9pm", "tier": "peak"})
    assert refused.status_code == 404
    sim.tool("check_availability")
    sim.hold(phone)
    assert sim.pay(sim.link(phone)) == "paid"

    # Brides and groups need the owner's yes or no; either way they keep their booking.
    for decision, question in (("APPROVE", "Bridal trial before the wedding, possible?"),
                               ("REJECT", "Can five of us get ready together?")):
        gap()
        phone, url = buyer("bridal inquiry")
        asked = sim.tool("log_objection", phone=phone, type="special_request", text=question)
        sim.wait(3)
        sim.owner(asked["escalation_ids"][0], decision)
        assert sim.pay(url) == "paid"

    # Pay only after a reminder.
    for minutes in (6, 6, 11, 11):
        gap()
        _, url = buyer("paid after reminder", "slot-2")
        sim.wait(minutes)
        assert sim.pay(url) == "paid"

    # Pays late, but nobody took the chair.
    for _ in range(2):
        gap()
        _, url = buyer("late payer, chair still free", "slot-3")
        sim.wait(20)
        assert sim.pay(url) == "paid"

    # Pays late, after someone else booked the chair.
    gap()
    _, late_url = buyer("late payer, chair taken", "slot-4")
    sim.wait(20)
    walk_in("slot-4")
    assert sim.pay(late_url) == "needs_refund"

    for sends_link in (True, True, False, False):
        gap()
        phone = new("ghoster")
        sim.hold(phone, "slot-3")
        if sends_link:
            sim.link(phone)
        sim.wait(20)

    for _ in range(3):
        gap()
        phone, _ = buyer("price haggler", "slot-4")
        sim.tool("log_objection", phone=phone, type="price", text="bahut mehenga hai")
        offer = sim.tool("request_discount", phone=phone, percent=10)
        sim.wait(3)
        assert sim.pay(offer["short_url"]) == "paid"

    # Ask for more than the cap: approved, rejected, and approved after the hold ran out.
    for decision, delay in (("APPROVE", 3), ("REJECT", 3), ("APPROVE", 25)):
        gap()
        phone, _ = buyer("haggler over the cap", "slot-5")
        asked = sim.tool("request_discount", phone=phone, percent=30)
        sim.wait(delay)
        sim.owner(asked["escalation_id"], decision)
        if decision == "APPROVE":
            [payment] = sim.query(
                "SELECT p.short_url FROM payments p JOIN leads l ON l.id = p.lead_id "
                "WHERE l.phone = ? AND p.status = 'created' AND p.discount_percent = 30", phone)
            assert sim.pay(payment["short_url"]) == "paid"
        sim.wait(20)

    gap()
    phone, url = buyer("upset client", "slot-5")
    sim.tool("log_objection", phone=phone, type="trust", text="this is a scam?", angry=True)
    assert sim.pay(url) == "paid"
    gap()
    phone, _ = buyer("upset client", "slot-5")
    for kind, angry in (("time", False), ("think", False), ("other", True)):
        sim.tool("log_objection", phone=phone, type=kind, text="stop messaging", angry=angry)
    sim.wait(20)

    for n in range(2):
        gap()
        phone = new("double-booking attempt")
        holds = together(lambda: sim.hold(phone, "slot-6"), lambda: sim.hold(phone, "slot-6"))
        assert holds[0]["seat_no"] == holds[1]["seat_no"]
        together(lambda: sim.link(phone), lambda: sim.link(phone))
        [payment] = sim.query(
            "SELECT p.short_url FROM payments p JOIN leads l ON l.id = p.lead_id "
            "WHERE l.phone = ? AND p.status = 'created'", phone)
        url = payment["short_url"]
        outcomes = together(lambda: sim.pay(url, f"evt_double_{n}"),
                            lambda: sim.pay(url, f"evt_double_{n}"))
        assert sorted(outcomes) == ["duplicate", "paid"], outcomes

    gap()
    open_window(sim, RACE_SLOT, "Last-chair race (1 chair)", "peak", 1)
    racers = [new("last-chair race") for _ in range(4)]
    results = together(*[lambda p=p: sim.hold(p, RACE_SLOT)["status"] for p in racers])
    assert sorted(results) == ["held", "sold_out", "sold_out", "sold_out"], results
    assert sim.pay(sim.link(racers[results.index("held")])) == "paid"

    sim.wait(30)
    return people


def metrics(sim: Sim, people: list) -> dict:
    conn = connect(sim.db_path)
    try:
        stats = collect(conn, sim.clock.now)
    finally:
        conn.close()

    double_booked = sim.query(
        "SELECT seat_id FROM payments WHERE status = 'paid' GROUP BY seat_id HAVING COUNT(*) > 1")
    sold = sim.query("SELECT COUNT(*) FROM seats WHERE status = 'sold'")[0][0]
    paid = sim.query("SELECT COUNT(*) FROM payments WHERE status = 'paid'")[0][0]
    assert not double_booked, "a chair was booked twice"
    assert sold == paid, f"{sold} booked chairs but {paid} paid payments"

    paid_phones = {row[0] for row in sim.query(
        "SELECT l.phone FROM leads l JOIN payments p ON p.lead_id = l.id WHERE p.status = 'paid'")}
    by_persona = {}
    for kind, phone, _ in people:
        row = by_persona.setdefault(kind, {"leads": 0, "paid": 0})
        row["leads"] += 1
        row["paid"] += phone in paid_phones

    return {
        "personas": len(people),
        "paid_leads": len(paid_phones),
        "conversion_percent": round(100 * len(paid_phones) / len(people), 1),
        "recovered_by_nudges": stats["nudge_recoveries"],
        "released_seats": stats["released_seats"],
        "escalations": dict(sorted(
            (row[0], row[1]) for row in sim.query(
                "SELECT reason, COUNT(*) FROM escalations GROUP BY reason"))),
        "refunds_needed": len(stats["needs_refund"]),
        "double_bookings": len(double_booked),
        "chairs_booked": sold,
        "advances_rupees": stats["revenue_paise"] / 100,
        "languages": dict(sorted(Counter(lang for _, _, lang in people).items())),
        "by_persona": by_persona,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", help="keep the data in this new file, to view on the dashboard")
    parser.add_argument("--json", help="also write the metrics to this file")
    args = parser.parse_args()
    kipps_contacts.disable()  # hard off switch: no Kipps Contacts calls from a simulation

    with simulation(args.db) as sim:
        result = metrics(sim, run(sim))

    text = json.dumps(result, indent=2)
    print(text)
    if args.json:
        Path(args.json).write_text(text + "\n", encoding="utf-8")

    print(f"\n{'Persona':<30}{'Leads':>6}{'Paid':>6}")
    print("-" * 42)
    for kind, row in result["by_persona"].items():
        print(f"{kind:<30}{row['leads']:>6}{row['paid']:>6}")
    print("-" * 42)
    print(f"{'Total':<30}{result['personas']:>6}{result['paid_leads']:>6}")
    print(f"\nConversion {result['conversion_percent']}%  |  "
          f"recovered by nudges {result['recovered_by_nudges']}  |  "
          f"released {result['released_seats']}  |  "
          f"escalations {sum(result['escalations'].values())}  |  "
          f"refunds {result['refunds_needed']}  |  "
          f"double bookings {result['double_bookings']}")


if __name__ == "__main__":
    main()
