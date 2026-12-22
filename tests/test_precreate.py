import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from brain import payments as service
from brain.clock import get_now
from brain.db import connect
from brain.routes.tools import PRECREATING, hold_seat
from tests.test_payments import PHONE, create_link, payments
from tests.test_tools import client, db_path, hold, query  # noqa: F401 (fixtures)


@pytest.fixture(autouse=True)
def precreate_on(monkeypatch):
    monkeypatch.setenv("PRECREATE_LINKS", "1")


@pytest.fixture
def razorpay(monkeypatch):
    """Count link creations; each takes a moment, and queued errors are raised first."""
    real = service.create_payment_link
    calls, errors = [], []

    def create(**kwargs):
        calls.append(kwargs)
        time.sleep(0.2)
        if errors:
            raise errors.pop(0)
        return real(**kwargs)

    monkeypatch.setattr(service, "create_payment_link", create)
    return calls, errors


def settle():
    deadline = time.monotonic() + 5
    while PRECREATING and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not PRECREATING


def events(db_path, action):
    rows = query(db_path, f"SELECT payload FROM events WHERE action = '{action}'")
    return [json.loads(row["payload"]) for row in rows]


def test_hold_returns_at_once_and_the_link_is_the_same_one(client, db_path, razorpay):
    started = time.monotonic()
    held = hold(client)
    assert time.monotonic() - started < 0.2  # did not wait for Razorpay
    link = create_link(client).json()
    settle()
    [payment] = payments(db_path)
    assert link["short_url"] == payment["short_url"] and len(razorpay[0]) == 1
    assert link["expires_at"] == held["hold_expires_at"]  # the deadline does not move
    assert payment["link_sent_at"] is not None


def test_a_prepared_link_is_not_treated_as_sent(client, db_path, razorpay, clock):
    hold(client)
    settle()
    [payment] = payments(db_path)
    assert payment["link_sent_at"] is None
    status = client.post("/tools/lead_status", headers={"X-Tool-Key": "test-key"},
                         json={"phone": PHONE}).json()
    assert status["stage"] == "held" and status["payment"] is None
    clock.advance(minutes=6)
    client.post("/admin/tick", headers={"X-Dashboard-Key": "dash-test"})
    assert [m["template"] for m in query(db_path, "SELECT template FROM outbox")] == ["seat_held"]

    assert create_link(client).json()["short_url"] == payment["short_url"]
    assert payments(db_path)[0]["link_sent_at"] is not None and len(razorpay[0]) == 1


def test_background_failure_falls_back_to_normal_creation(client, db_path, razorpay):
    razorpay[1].append(RuntimeError("network down"))
    assert hold(client)["status"] == "held"
    settle()
    assert payments(db_path) == [] and events(db_path, "payment_link_failed")
    assert create_link(client).status_code == 200
    assert len(razorpay[0]) == 2 and len(payments(db_path)) == 1


def test_unexpected_background_error_is_logged(client, db_path, monkeypatch):
    monkeypatch.setattr(service, "_link_for_hold", lambda *args: 1 / 0)
    assert hold(client)["status"] == "held"
    settle()
    assert events(db_path, "link_precreate_failed") == [{"error": "ZeroDivisionError"}]


def test_twenty_concurrent_calls_make_one_link(db_path, razorpay):
    now = get_now()
    conn = connect(db_path)
    hold_seat(conn, PHONE, "slot-1", "early", now)
    conn.close()
    barrier = threading.Barrier(20)

    def ask(number):
        own = connect(db_path)
        try:
            barrier.wait(timeout=10)
            return service.create_link_for_hold(own, PHONE, now, send=number % 2 == 0)["short_url"]
        finally:
            own.close()

    with ThreadPoolExecutor(max_workers=20) as pool:
        urls = set(pool.map(ask, range(20)))
    assert len(urls) == 1 and len(razorpay[0]) == 1 and len(payments(db_path)) == 1
    assert len(events(db_path, "create_payment_link")) >= 1


def test_waiting_too_long_does_not_make_a_second_link(client, db_path, razorpay, monkeypatch):
    monkeypatch.setattr(service, "LINK_WAIT_SECONDS", 0.01)
    hold(client)
    deadline = time.monotonic() + 5
    while not razorpay[0] and time.monotonic() < deadline:
        time.sleep(0.005)
    assert create_link(client).status_code == 503
    settle()
    assert len(razorpay[0]) == 1 and len(payments(db_path)) == 1
