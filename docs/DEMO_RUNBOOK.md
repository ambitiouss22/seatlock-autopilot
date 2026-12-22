# Demo runbook (separate database, port 8001)

All commands are PowerShell, run from the project folder. `seatlock.db` is never used.

## How it is wired

- The database path is `DB_PATH` (`brain/config.py`, default `seatlock.db`). The demo uses `demo.db`.
- The backend base URL is wherever uvicorn listens. Here: `http://127.0.0.1:8001`.
- `scripts/simulate_personas.py` and `scripts/load_demo_data.py` do **not** call a running server.
  They run the real app in-process (test client, fake clock, mock payments) against a *new* database
  file and refuse to write to an existing one (the loader refuses `seatlock.db` outright). So the
  30 personas are played into `demo.db` first, and the server on 8001 only reads that file.
- Secrets (`TOOL_KEY`, `DASHBOARD_KEY`, `OWNER_PHONE`) come from `.env`. Keep `RAZORPAY_MOCK=1` and
  `KIPPS_MOCK=1` for a demo.

## 1. Load the demo data (about 20 seconds, no server)

Held chairs last about 16 minutes, so do this just before the demo. `--force` replaces `demo.db`
only.

```powershell
Remove-Item Env:DB_PATH -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe scripts\load_demo_data.py --force
```

## 2. Window 1: backend on 8001 with demo.db

```powershell
$env:DB_PATH = "demo.db"
$env:SEATLOCK_OFFLINE = "1"
.\.venv\Scripts\python.exe -m uvicorn brain.main:app --port 8001
```

`SEATLOCK_OFFLINE=1` is a hard switch: at startup it turns the Kipps Contacts sync off for the
whole server, whatever `.env` says. **Do not skip it.** Clearing `KIPPS_WEBHOOK_URL` and
`KIPPS_WEBHOOK_KEY` in PowerShell does not work: `$env:NAME = ""` deletes the variable, so the app
then loads the real values from `.env`. The server prints a warning on startup when the switch is
on; if you do not see "SEATLOCK_OFFLINE is on", stop and restart it.

Check from window 2: `Invoke-RestMethod http://127.0.0.1:8001/health`

## 3. Window 2: replay the personas (optional, writes to a different new file)

This does not touch the server or `demo.db`. It prints the conversion table and keeps its own data
in a new file:

```powershell
.\.venv\Scripts\python.exe scripts\simulate_personas.py --db demo-run2.db --json demo-run2.json
```

To view that run instead, stop window 1, then start it again with `$env:DB_PATH = "demo-run2.db"`.
Delete `demo-run2.db` before running the command again, because the simulator will not overwrite.

## 4. Browser

Open <http://127.0.0.1:8001/dashboard>. User name: anything. Password: `DASHBOARD_KEY` from `.env`.

## What you should see (seeded data, 34 leads)

- Chairs: 20 sold, 4 held (they expire about 16 minutes after loading), 13 free.
- Payments: 20 paid, 1 needs refund (the late payer whose chair was taken), 7 created links
  (including the held ones), 4 superseded.
- Funnel: about 20 of 30 simulated leads paid; some paid after a reminder (nudge recoveries);
  several holds released (ghosters).
- Pending escalations (6): a discount above the cap (30%), a special request (bridal trial), the
  refund, two angry clients and one repeated-objections case. Approved and rejected ones appear in
  history.
- Refunds due: 1.
- Outbox: messages in Hinglish, Hindi and English.

Approve a pending item as the owner (replace the id and `OWNER_PHONE`):

```powershell
$h = @{ "X-Tool-Key" = "<TOOL_KEY from .env>" }
Invoke-RestMethod -Method Post http://127.0.0.1:8001/tools/owner_reply -Headers $h `
  -ContentType "application/json" -Body '{"from_phone":"<OWNER_PHONE>","text":"APPROVE <id>"}'
```

## Reset

Stop window 1 (the loader cannot replace a file in use), then repeat step 1.
