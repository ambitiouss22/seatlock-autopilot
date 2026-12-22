# Architecture

One FastAPI process and one SQLite file (WAL mode). The Kipps WhatsApp agent does the talking; this
backend owns the seats, the money and the timers.

## Parts

- **Tool endpoints** (`brain/routes/tools.py`, `sales.py`): the seven tools the agent calls, plus
  `owner_reply`. Guarded by `X-Tool-Key`. `log_objection` is deliberately tolerant of loose
  LLM-style input.
- **Seat claim**: the one place a chair changes hands; see below.
- **Payments** (`payments.py`, `razorpay_svc.py`): creates or finds the link; mock mode by default.
- **Webhook** (`routes/webhooks.py`): verifies and applies Razorpay's `payment_link.paid`.
- **Timers** (`lifecycle.py`): nudge, last call and release, run every `TICK_SECONDS`.
- **Escalations** (`escalations.py`): the owner approval lane.
- **Messenger / outbox** (`messenger.py`, `kipps.py`): every outgoing message is a row in `outbox`.
  With `KIPPS_MOCK=1` it is recorded, not sent.
- **Dashboard** (`routes/admin.py`, `stats.py`, `dashboard.html`): read-only view, guarded by
  `DASHBOARD_KEY`.

```mermaid
flowchart TD
    user(["WhatsApp user"]) <--> agent["Kipps WhatsApp agent<br/>(LLM)"]
    agent -->|"X-Tool-Key"| tools["Tool endpoints<br/>/tools/*"]
    tools -->|"hold_seat"| claim["Atomic seat claim"]
    claim --> db[("SQLite<br/>seats, leads, payments,<br/>events, outbox")]
    claim -.->|"background task"| link["Razorpay payment link<br/>found by reference_id, else created"]
    tools -->|"create_payment_link"| link
    link --> db
    link --> pay(["Lead pays on Razorpay"])
    pay -->|"payment_link.paid, signed"| hook["/webhooks/razorpay"]
    hook -->|"seat still theirs"| sold["Seat sold<br/>confirmation queued"]
    hook -->|"seat already taken"| refund["needs_refund"]
    sold --> db

    subgraph timers["Timers, every TICK_SECONDS"]
        nudge["Nudge<br/>5 min after the link is sent"]
        last["Last call<br/>10 min after"]
        release["Release<br/>when the hold expires"]
    end
    db --> timers
    timers --> db

    subgraph owner_lane["Owner approval lane"]
        esc["Escalation<br/>discount above cap, angry lead,<br/>third objection, refund due"]
        owner(["Owner replies<br/>APPROVE id / REJECT id"])
    end
    tools --> esc
    refund --> esc
    esc --> owner
    owner -->|"owner_reply"| tools

    db --> outbox["Outbox<br/>(mock: recorded, not sent)"]
    db --> dash["/dashboard"]
```

## How Kipps is used

- **WhatsApp Agent:** the chat and the 7 function calls. It talks; the backend decides.
- **Contacts + Workflow Campaign:** `brain/kipps_contacts.py` POSTs a lead to a Campaign webhook
  (`Authorization: Api-Key ...`) after a hold, a payment link, a nudge or last call, a payment, a
  release, an escalation and a refund flag. Kipps matches on phone, so repeats update one contact.
  A router on `booking_status = needs_owner` notifies the owner on WhatsApp.

```mermaid
flowchart LR
    events["hold, link, nudge,<br/>paid, release,<br/>escalation, refund"] --> queue["one background worker<br/>(in order, never blocks)"]
    queue -->|"POST, 5 s timeout"| hook["Kipps Campaign webhook"]
    hook --> contact["Kipps Contact<br/>custom fields"]
    contact --> router{"booking_status =<br/>needs_owner?"}
    router -->|yes| owner(["Owner WhatsApp"])
    queue --> log["events table<br/>synced / refused / failed"]
```

Payload: `phone` (E.164), `first_name` (or "Guest"), `slot`, `booking_status`, `advance_paid`
(rupees), `language`; all strings. Setup: create the four Text custom fields (`slot`,
`booking_status`, `advance_paid`, `language`), map them in the Campaign webhook, add the router, and
set `KIPPS_WEBHOOK_URL` and `KIPPS_WEBHOOK_KEY`.

It is best effort: it never raises, a failure is logged and the sale carries on, and without both
settings it does nothing. One worker keeps a lead's updates in order, so a long Kipps outage queues
them in memory (lost on restart; the next event for the lead corrects the contact). The simulators
and demo loader call `kipps_contacts.disable()`, a switch no setting can undo. The httpx logger is
held at WARNING because it would otherwise print the webhook URL.

## Atomic seat claims

A claim is `BEGIN IMMEDIATE` followed by a single `UPDATE ... RETURNING` that picks the lowest seat
that is free, or held with an expired hold. `BEGIN IMMEDIATE` takes SQLite's write lock before
anything is read, so two requests cannot both see the last seat as free. A test sends 50 threads
after one seat: one gets it and 49 are told it is sold out. A lead who already holds a seat gets the
same one back.

## Payment links

- A hold lasts 16 minutes. Razorpay needs a link to expire at least 15 minutes ahead.
- The link is prepared in the background as soon as the seat is held, so a slow connection to
  Razorpay is usually over before the lead asks. A prepared link is not counted as sent, and gets no
  nudge, until the lead asks for it.
- One lock per hold means one link per hold. A request waits up to 35 seconds for a link that is
  being prepared, then returns 503 rather than creating a second one.
- Its `reference_id` comes from the hold and the amount, and Razorpay is asked for it before a link
  is created. A link left behind by a timed-out request is therefore found again.
- API calls happen outside database transactions.

The lock lives in memory, so **run one server process**.

## Idempotent webhooks

1. The HMAC signature is checked against the exact bytes received. An unset secret rejects all.
2. The Razorpay event id is stored with the payment, so a repeat returns `duplicate`.
3. A payment already processed, or with the wrong amount, changes nothing.
4. Nudges, last calls, releases and confirmations each have a unique key in the `actions` table, so
   they happen once even if a timer runs twice.

## Failure handling

| What goes wrong | What happens |
|---|---|
| Razorpay cannot be reached | Connection errors are retried once. The hold stays, the call returns 502, and the error class and Razorpay's description go to `events`. |
| Read timeout | Not retried, because the link may exist. The next request looks it up. |
| Preparing a link fails | Logged to `events`. `create_payment_link` then creates it as usual. |
| Payment arrives after the seat is taken | Marked `needs_refund` and escalated. Refunds are manual. |
| A replaced link is paid | The money is still recorded and the seat confirmed if it is free for that lead. |
| A message cannot be sent | Marked `failed`. The sale or hold is not undone. |
| A timer run crashes | Logged; the next run carries on. |
| Server restarts | Seats, payments and timers are in the database. A link being prepared is created on request. |

## Data model

SQLite, schema in `db/schema.sql`.

| Table | Holds |
|---|---|
| `leads` | One row per phone number (digits only, with country code) |
| `seats` | One row per chair: `slot`, `seat_no`, `status` (free, held, sold), `lead_id`, `hold_expires_at`, `tier` |
| `slot_names` | The name people see for each slot id |
| `price_tiers` | Advance per tier, in paise |
| `payments` | Link, amount, status (created, paid, superseded, needs_refund), Razorpay ids; event and payment ids are unique |
| `actions` | A unique key per once-only thing: nudge, last call, release, confirmation |
| `objections` | What the lead objected to, with its type |
| `escalations` | Owner requests: reason, payload, status (pending, approved, rejected); one pending per dedupe key |
| `outbox` | Every message: recipient, template, language, text, status |
| `events` | Audit log of every tool call, webhook and timer action |
