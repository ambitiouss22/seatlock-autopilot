# 3-minute demo: Aurelia Studio

Aurelia Studio is a made-up salon used as a placeholder. Styling chairs are limited, Monday to Sunday, and
clients pay a small booking advance to keep one.

## Before you start

1. `.\.venv\Scripts\python.exe scripts\load_demo_data.py --force` (just before the demo: the held
   chairs last 16 minutes).
2. Window 1: `$env:DB_PATH = "demo.db"; $env:SEATLOCK_OFFLINE = "1"`, then start the server (README,
   "Run"). The second variable keeps demo leads out of real Kipps Contacts.
3. Window 2: set up `$headers` and `Call` from the README.
4. Browser: open `/dashboard` and sign in. Check that `OWNER_PHONE` is set in `.env`.
5. Live WhatsApp needs a connected Kipps agent, which is **not yet verified**. Without it, use the
   PowerShell calls below and say so.

## Script

**0:00 Hook.** "Salons lose bookings, Monday to Sunday, between 'how much?' and 'paid', and no-shows cost a
chair. SeatLock holds the chair, takes the advance, chases it and only calls the owner when a human
is needed."

**0:20 Live chat.** On WhatsApp ask in Hinglish for a Sunday morning chair. Or:

```powershell
Call check_availability @{}
Call hold_seat @{ phone = "919811111111"; slot = "slot-3"; tier = "peak" }
Call create_payment_link @{ phone = "919811111111" }
```

Say: "₹499 is a booking advance, adjusted against the service bill." (TODO(owner): confirm this
policy.)

**0:55 Chair race.** "Fifty people go for the last chair at once."
`.\.venv\Scripts\python.exe -m pytest -q -k concurrent_holds` passes only if exactly one gets it.

**1:15 Nudge recovery.** Timers take 5 minutes, so show them on a fake clock:
`.\.venv\Scripts\python.exe scripts\simulate_close.py`. Point at the nudge, the reduced advance, the
payment and the repeated webhook returning `duplicate`.

**1:50 Owner approval.** A bride asks for a trial:

```powershell
$asked = Call log_objection @{ phone = "919811111111"; type = "special_request"; text = "Bridal trial next week?" }
```

Show it under "Pending escalations", then approve as the owner:

```powershell
Call owner_reply @{ from_phone = "<OWNER_PHONE>"; text = "APPROVE $($asked.escalation_ids[0])" }
```

**2:20 Dashboard.** Chairs per window, Monday to Sunday, funnel, advances collected, refunds due, and
the outbox showing which language each lead got.

**2:40 Numbers.** From 30 simulated leads: 20 paid (66.7%), 6 paid after a reminder, 10 holds
released, 9 sent to the owner, 1 refund flagged, **0 double bookings**.

Say what these are: the personas are scripted, so conversion and recovery show that the flows work.
They do not predict real sales. "Paid after a reminder" includes late payers, and it does not prove
the reminder caused the payment.
