"""One lead from first message to a confirmed booking, on a fake clock."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.sim import simulation

PHONE = "919876543210"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", help="keep the data in this new file, to view on the dashboard")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    with simulation(args.db) as sim:
        start = sim.clock.now
        seen = 0

        def step(title: str, result=None) -> None:
            nonlocal seen
            elapsed = int((sim.clock.now - start).total_seconds() // 60)
            print(f"\n[+{elapsed:>2} min] {title}")
            if result is not None:
                print(f"    -> {result}")
            for row in sim.query("SELECT * FROM outbox WHERE id > ? ORDER BY id", seen):
                seen = row["id"]
                print(f"    message ({row['lang']}, {row['template']}): {row['text']}")

        step("Lead asks what is free", sim.tool("check_availability"))
        step("Lead writes in Hinglish", sim.tool("set_language", phone=PHONE, lang="hinglish"))
        step("Chair held", sim.hold(PHONE))
        step("Payment link sent", sim.link(PHONE))
        sim.wait(6)
        step("No payment yet, the timer nudges")
        step("Lead says it is expensive", sim.tool(
            "log_objection", phone=PHONE, type="price", text="thoda mehenga hai"))
        offer = sim.tool("request_discount", phone=PHONE, percent=10)
        step("10% is within the cap, new link", offer)
        sim.wait(2)
        step("Lead pays", sim.pay(offer["short_url"], "evt_close"))
        step("Razorpay sends the same event again", sim.pay(offer["short_url"], "evt_close"))
        sim.wait(20)
        step("20 minutes later, nothing more is sent")
        step("Final status", sim.tool("lead_status", phone=PHONE))


if __name__ == "__main__":
    main()
