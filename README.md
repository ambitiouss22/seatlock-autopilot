# SeatLock Autopilot

Demo Video- https://youtu.be/mY3kzNEs_UU

A salon appointment sales autopilot for **Aurelia Studio** (a fictional brand), built for the Kipps
WhatsApp Agent. The agent does the talking. This FastAPI backend owns the chairs, the money and the
timers, so a chair is never sold twice.

Built for the Kipps.AI Developer Hackathon. Honest limits are in `docs/SUBMISSION.md`.

## The flow

Appointments run Monday to Sunday.

chat → pick a service → pick a day and time → check live chair capacity → hold a chair for
16 minutes → Razorpay test payment link → paid → confirmed.

## Services menu

The agent first shows the services menu (haircut, hair spa, colour, facial, manicure and pedicure,
bridal makeup), then asks for a day and time and checks live chair availability for that slot before
holding it. The booking advance is set by the window and is adjusted in the final bill: Rs 499 for Saturday 11:00 AM and Sunday 11:00 AM, Rs 299 for Saturday 4:00 PM and every Monday to Friday window.
The full menu and the conversation order are in `docs/KIPPS_AGENT_SETUP.md`.

Limit: the menu is handled by the agent. Seat capacity is locked at chair level and is shared across
services; service-wise duration is a next step.

## The 7 tools the Kipps agent calls

All are `POST /tools/<name>` with an `X-Tool-Key` header. Examples are in `docs/KIPPS_AGENT_SETUP.md`.

| Tool | Does |
|---|---|
| `check_availability` | Free chairs per window and the advance for each |
| `hold_seat` | Claims one chair for 16 minutes |
| `create_payment_link` | Razorpay test-mode link for the held chair |
| `lead_status` | Where this lead is: held, link sent, paid, released |
| `log_objection` | Records price, time, trust, "let me think" or a special request. Accepts loose input and never returns 422 |
| `set_language` | Hinglish, Hindi or English for later messages |
| `request_discount` | Within the cap: a new link. Above it: asks the owner |

`owner_reply` (the owner's `APPROVE <id>` / `REJECT <id>`) is also a tool endpoint.

## What the backend does by itself

- **Atomic chair claim:** `BEGIN IMMEDIATE` plus one `UPDATE ... RETURNING`. A test sends 50 threads
  after one chair; one wins.
- **Idempotent Razorpay webhook:** HMAC-checked against the exact bytes; a repeated event returns
  `duplicate`.
- **Timers:** nudge at +5 minutes after the link, last call at +10, release at expiry.
- **Owner approval lane:** a big discount, an angry lead, a third objection or a special request goes
  to the owner, who replies `APPROVE <id>` or `REJECT <id>`.
- **Refunds list:** a payment that arrives after the chair went elsewhere is marked `needs_refund`.
  Refunds are **not** issued automatically.

## How Kipps is used

1. **Kipps WhatsApp Agent:** the chat, plus the 7 function calls above.
2. **Kipps Contacts + Workflow Campaign:** after every lead event the backend POSTs the lead to a
   Campaign webhook, so the contact in Kipps always shows where the lead is. A router on
   `booking_status = needs_owner` sends the owner a WhatsApp notification.

Per event it sends `phone` (E.164, the match key), `first_name` (or "Guest"), `slot`,
`booking_status`, `advance_paid` (rupees) and `language`. Every value is a string, because the
custom fields are Text. `booking_status` is one of `held`, `link_sent`, `nudged`, `paid`,
`released`, `needs_owner`, `refund_due`.

Setup in Kipps:

1. Create four custom contact fields, all type **Text**: `slot`, `booking_status`, `advance_paid`,
   `language`.
2. Create a Workflow Campaign with a webhook trigger. Map `phone` to the contact phone, `first_name`
   to first name, and each custom field to the field of the same name.
3. Add a router on `booking_status = needs_owner` that sends the owner a WhatsApp message.
4. Put the webhook URL and key in `.env` as `KIPPS_WEBHOOK_URL` and `KIPPS_WEBHOOK_KEY`.

The sync runs in the background, never delays a request, and does nothing unless both settings are
set. Each attempt is logged to Recent Events (for example "Synced Lead •••1234 to Kipps Contacts
(paid)"), and the dashboard counts successes. The key and the URL are never logged. The simulators
and the demo loader have a hard off switch and never call Kipps.

## Dashboard and simulator

- Dashboard: `/dashboard` (any user name, `DASHBOARD_KEY` as the password). Chairs per window, funnel,
  advances, pending escalations, refunds due and the outbox. It refreshes every 5 seconds.
- `scripts/simulate_personas.py` plays 30 scripted salon leads through the real endpoints on a fake
  clock with mocks, and prints conversion, nudge recoveries, releases, escalations and refunds. The
  personas are scripted, so the numbers show the flows work, not what real sales will be.

## Setup (Windows PowerShell)

```powershell
if (-not (Test-Path .venv)) { py -3.13 -m venv .venv }
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }   # then set long random keys
.\.venv\Scripts\python.exe -m db.seed
```

Keep `RAZORPAY_MOCK=1` or use `rzp_test_` keys (live keys are refused), and keep `KIPPS_MOCK=1`.
Settings are listed in `.env.example`.

## Run

```powershell
.\.venv\Scripts\python.exe -m uvicorn brain.main:app --port 8000
```

For a demo on a separate database and port 8001, follow **`docs/DEMO_RUNBOOK.md`**. It never touches
`seatlock.db`. The demo server must be started with `$env:SEATLOCK_OFFLINE = "1"` (with
`$env:DB_PATH = "demo.db"`), which switches the Kipps Contacts sync off for that process so demo
leads never reach real Kipps Contacts:

```powershell
$env:DB_PATH = "demo.db"; $env:SEATLOCK_OFFLINE = "1"
.\.venv\Scripts\python.exe -m uvicorn brain.main:app --port 8001
```

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

148 passing at the time of writing. No test makes a real network call.

## More

`docs/ARCHITECTURE.md` (components, data model), `docs/SUBMISSION.md` (pitch and limitations),
`docs/KIPPS_AGENT_SETUP.md` (agent setup), `docs/DEMO_RUNBOOK.md` (demo).
