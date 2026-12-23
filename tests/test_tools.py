import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from brain.db import connect
from brain.main import app
from brain.routes.tools import hold_seat
from db.seed import seed

KEY = {"X-Tool-Key": "test-key"}


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = str(tmp_path / "test.db")
    monkeypatch.setenv("DB_PATH", path)
    monkeypatch.setenv("TOOL_KEY", "test-key")
    conn = connect(path)
    seed(conn)
    conn.close()
    return path


@pytest.fixture
def client(db_path):
    with TestClient(app) as test_client:
        yield test_client


def query(db_path, sql):
    conn = connect(db_path)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def free(client, slot="slot-1"):
    slots = client.post("/tools/check_availability", headers=KEY).json()["slots"]
    return next(s["free"] for s in slots if s["slot"] == slot)


def hold(client, phone="+91 98765 43210"):
    body = {"phone": phone, "slot": "slot-1", "tier": "early"}
    return client.post("/tools/hold_seat", headers=KEY, json=body).json()


@pytest.mark.parametrize("headers", [{}, {"X-Tool-Key": "wrong"}])
@pytest.mark.parametrize("path", ["/tools/check_availability", "/tools/hold_seat"])
def test_401_without_valid_key(client, db_path, path, headers):
    assert client.post(path, headers=headers).status_code == 401
    events = query(db_path, "SELECT payload FROM events WHERE action != 'seed'")
    assert [json.loads(e["payload"]) for e in events] == [{"outcome": "rejected", "status": 401}]


def test_hold_reduces_availability_once_per_lead(client, db_path):
    assert free(client) == 6
    first = hold(client)
    assert first["status"] == "held"
    assert free(client) == 5
    again = hold(client, phone="919876543210")  # same lead, different formatting
    assert again == {**first, "status": "already_held"}
    assert free(client) == 5
    logged = query(db_path, "SELECT COUNT(*) FROM events WHERE action = 'hold_seat'")
    assert logged[0][0] == 2


def test_expired_hold_is_reclaimable(client, db_path):
    first = hold(client)
    query(db_path, "UPDATE seats SET hold_expires_at = datetime('now', '-1 second')")
    assert free(client) == 6
    second = hold(client, phone="919999999999")
    assert second["status"] == "held"
    assert second["seat_no"] == first["seat_no"]


def test_concurrent_holds_on_last_chair(db_path):
    query(db_path, "UPDATE seats SET status = 'sold' WHERE slot = 'slot-1' AND seat_no > 1")
    threads = 50
    barrier = threading.Barrier(threads)

    def attempt(i):
        conn = connect(db_path)
        try:
            barrier.wait(timeout=10)
            return hold_seat(conn, f"9190000000{i:02d}", "slot-1", "early")["status"]
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=threads) as pool:
        results = list(pool.map(attempt, range(threads)))

    assert results.count("held") == 1
    assert results.count("sold_out") == 49


def test_slot_names_in_responses_and_messages(client, db_path):
    slots = client.post("/tools/check_availability", headers=KEY).json()["slots"]
    weekend = [s for s in slots if s["slot_name"].startswith(("Sat", "Sun"))]
    assert [(s["slot"], s["slot_name"], s["tier"], s["amount_paise"]) for s in weekend] == [
        ("slot-1", "Sat 11:00 AM", "peak", 49900), ("slot-2", "Sat 4:00 PM", "off-peak", 29900),
        ("slot-3", "Sun 11:00 AM", "peak", 49900)]
    held = hold(client)
    assert (held["slot"], held["slot_name"], held["amount_paise"]) == ("slot-1", "Sat 11:00 AM", 49900)
    text = query(db_path, "SELECT text FROM outbox")[0]["text"]
    assert "Sat 11:00 AM" in text and "slot-1" not in text and "₹499" in text
    assert "Aurelia Studio" in text and "adjust" in text
    status = client.post("/tools/lead_status", headers=KEY, json={"phone": "919876543210"}).json()
    assert status["seat"]["slot_name"] == "Sat 11:00 AM"


@pytest.mark.parametrize("sent", ["early", "regular", "peak", "off-peak"])
def test_the_window_decides_the_advance(client, sent):
    """Old and new tier names are accepted; neither changes what a window costs."""
    body = {"phone": "919876543210", "slot": "slot-2", "tier": sent}
    held = client.post("/tools/hold_seat", headers=KEY, json=body).json()
    assert (held["tier"], held["amount_paise"]) == ("off-peak", 29900)


def test_unknown_tier_is_still_refused(client):
    body = {"phone": "919876543210", "slot": "slot-1", "tier": "vip"}
    assert client.post("/tools/hold_seat", headers=KEY, json=body).status_code == 422


@pytest.mark.parametrize("day", ["Thu", "thu", "Thursday", "thursday", " THURS. "])
def test_thursday_availability_accepts_loose_day_names(client, day):
    slots = client.post("/tools/check_availability", headers=KEY, json={"day": day}).json()["slots"]
    assert [(s["slot_name"], s["free"], s["amount_paise"]) for s in slots] == [
        ("Thu 11:00 AM", 6, 29900), ("Thu 2:00 PM", 6, 29900),
        ("Thu 5:00 PM", 6, 29900), ("Thu 7:00 PM", 6, 29900)]


def test_unknown_day_is_rejected(client):
    res = client.post("/tools/check_availability", headers=KEY, json={"day": "someday"})
    assert res.status_code == 422


def test_thursday_hold_and_full_window(client):
    def hold(n):
        body = {"phone": f"9190000000{n:02d}", "slot": "slot-thu-1400", "tier": "off-peak"}
        return client.post("/tools/hold_seat", headers=KEY, json=body).json()

    first = hold(1)
    assert (first["status"], first["slot_name"], first["amount_paise"]) == ("held", "Thu 2:00 PM", 29900)
    assert [hold(n)["status"] for n in range(2, 7)] == ["held"] * 5
    assert hold(7)["status"] == "sold_out"
    assert free(client, "slot-thu-1400") == 0


def test_weekday_windows_are_off_peak_and_weekend_is_unchanged(client):
    slots = client.post("/tools/check_availability", headers=KEY).json()["slots"]
    weekend = {"Sat 11:00 AM": 49900, "Sat 4:00 PM": 29900, "Sun 11:00 AM": 49900}
    assert len(slots) == 23
    assert {s["slot_name"]: s["amount_paise"] for s in slots if s["slot_name"] in weekend} == weekend
    assert {s["amount_paise"] for s in slots if s["slot_name"] not in weekend} == {29900}
