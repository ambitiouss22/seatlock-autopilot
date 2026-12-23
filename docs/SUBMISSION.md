# Submission: SeatLock Autopilot

## Pitch (about 150 words)

Salons lose bookings, Monday to Sunday, in the gap between "how much?" and "paid". Chairs are limited, and a
client who vanishes after asking costs the salon a slot it could have sold.

SeatLock Autopilot turns the Kipps WhatsApp Agent into a salon sales autopilot for Aurelia Studio, a
fictional brand. The agent chats in Hinglish, Hindi or English, checks live chair capacity, holds a
chair for 16 minutes and sends a Razorpay payment link. The backend does what an LLM should not be
trusted with: it claims chairs atomically, so two buyers never get the same one, and it confirms
payments through a signed, idempotent webhook. It nudges at 5 minutes, makes a last call at 10 and
releases the chair on expiry. When a lead wants a bigger discount, is angry, or asks for a bridal
trial, the owner approves or rejects by replying on WhatsApp. A late payment for a chair someone else
took lands on a refund list instead of being lost.

## What is novel

- The LLM talks; the database decides. Chair claims are one atomic `UPDATE ... RETURNING`, tested
  with 50 concurrent buyers.
- Sales timers (nudge, last call, release) run in the backend, so they happen even if the chat goes
  quiet.
- A human-in-the-loop lane: the owner approves or rejects a discount or special request with
  `APPROVE <id>` / `REJECT <id>`.
- Tools built for an LLM caller: `log_objection` takes loose input (synonyms, "yes"/"no", missing
  fields) and answers with a short `message` instead of a 422.
- A 30-persona simulator on a fake clock exercises the whole flow, including races, late payers and
  duplicate webhooks, and reports 0 double bookings.

## Known limitations and honesty notes

- **WhatsApp delivery.** Live WhatsApp delivery of replies was blocked by Meta error 131037 (display
  name approval pending), so the demo shows replies in the Kipps Inbox.
- **Timed messages.** Backend-initiated timed messages (nudge, last call) and the confirmation are
  recorded in the outbox in mock mode. They are demonstrated with the simulator and fake clock, not
  on live WhatsApp.
- **Discount flow in the live agent.** In the live Kipps agent the free-tier Gemini model sometimes
  skipped the `request_discount` call. The discount and owner-approval flows are therefore
  demonstrated through the backend, the tests and the simulator.
- **Payments** use Razorpay test mode. No real money moves. Refunds are listed, not issued.
- **Hosting.** The live endpoint runs on a free ngrok URL from my laptop, so it is only up while the
  laptop and tunnel are.
- **Simulated numbers.** Conversion and recovery figures come from scripted personas. They show the
  flows work; they do not predict real sales.
- **No calendar dates.** Windows are weekly slots without calendar dates, so once a window's chairs
  are booked it stays full until released. Unpaid holds expire on their own; nothing releases a paid
  chair automatically yet.
- **Single process.** Link creation uses an in-memory lock, so run one server process.
