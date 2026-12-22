"""Shared harness for the simulators: a throwaway database, mocks only and a fake clock."""
import hashlib
import hmac
import os
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

from brain import kipps_contacts
from brain.clock import FakeClock, get_now
from brain.db import connect
from brain.main import app
from db.seed import seed
from scripts.simulate_webhook import build_payload

OWNER = "919000000001"
ENV = {
    "TOOL_KEY": "sim-tool-key",
    "DASHBOARD_KEY": "sim-dashboard-key",
    "RAZORPAY_MOCK": "1",
    "RAZORPAY_KEY_ID": "",
    "RAZORPAY_KEY_SECRET": "",
    "RAZORPAY_WEBHOOK_SECRET": "sim-webhook-secret",
    "KIPPS_MOCK": "1",
    "KIPPS_WEBHOOK_URL": "",  # no network calls from a simulation
    "KIPPS_WEBHOOK_KEY": "",
    "OWNER_PHONE": OWNER,
    "DISCOUNT_CAP_PERCENT": "10",
    "TICK_SECONDS": "0",
    "PRECREATE_LINKS": "0",  # keeps simulator runs repeatable
}


class Sim:
    def __init__(self, client: TestClient, clock: FakeClock, db_path: str):
        self.client, self.clock, self.db_path = client, clock, db_path

    def tool(self, name: str, **body) -> dict:
        response = self.client.post(
            f"/tools/{name}", json=body or None, headers={"X-Tool-Key": ENV["TOOL_KEY"]})
        response.raise_for_status()
        return response.json()

    def hold(self, phone: str, slot: str = "slot-1") -> dict:
        return self.tool("hold_seat", phone=phone, slot=slot, tier="peak")

    def link(self, phone: str) -> str:
        return self.tool("create_payment_link", phone=phone)["short_url"]

    def pay(self, url: str, event_id: str | None = None) -> str:
        """Razorpay reporting that the link at url was paid."""
        [payment] = self.query("SELECT * FROM payments WHERE short_url = ?", url)
        body = build_payload(payment)
        signature = hmac.new(
            ENV["RAZORPAY_WEBHOOK_SECRET"].encode(), body, hashlib.sha256).hexdigest()
        response = self.client.post("/webhooks/razorpay", content=body, headers={
            "X-Razorpay-Signature": signature,
            "X-Razorpay-Event-Id": event_id or f"evt_{uuid.uuid4().hex}",
        })
        response.raise_for_status()
        return response.json()["status"]

    def wait(self, minutes: float) -> None:
        """Move the clock on, ticking each minute as the live loop would."""
        end = self.clock.now + timedelta(minutes=minutes)
        while self.clock.now < end:
            self.clock.now = min(end, self.clock.now + timedelta(minutes=1))
            self.client.post(
                "/admin/tick", headers={"X-Dashboard-Key": ENV["DASHBOARD_KEY"]}).raise_for_status()

    def owner(self, escalation_id: int, decision: str = "APPROVE") -> dict:
        return self.tool("owner_reply", from_phone=OWNER, text=f"{decision} {escalation_id}")

    def query(self, sql: str, *params) -> list:
        conn = connect(self.db_path)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()


@contextmanager
def simulation(db_path: str | None = None):
    """Yield a Sim on a new database. Never touches .env settings or an existing database."""
    kipps_contacts.disable()  # a simulation never talks to Kipps, whatever the environment says
    if db_path and Path(db_path).exists():
        sys.exit(f"{db_path} already exists; simulators only write to a new database")
    path = db_path or str(Path(tempfile.mkdtemp(prefix="seatlock-sim-")) / "sim.db")
    os.environ.update(ENV, DB_PATH=path)
    conn = connect(path)
    try:
        seed(conn)
    finally:
        conn.close()
    clock = FakeClock()
    clock.advance(hours=-3)  # so a dashboard opened afterwards shows past times
    app.dependency_overrides[get_now] = clock
    try:
        with TestClient(app) as client:
            yield Sim(client, clock, path)
    finally:
        app.dependency_overrides.pop(get_now, None)
