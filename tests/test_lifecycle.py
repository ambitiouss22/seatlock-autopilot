from brain.db import connect
from brain.lifecycle import tick
from scripts.simulate_webhook import build_payload
from tests.test_payments import PHONE, create_link, first_seat, payments, send
from tests.test_tools import KEY, client, db_path, hold, query  # noqa: F401 (fixtures)

DASH = {"X-Dashboard-Key": "dash-test"}


def run_tick(db_path, now):
    conn = connect(db_path)
    try:
        return tick(conn, now)
    finally:
        conn.close()


def sent(db_path):
    return [r["template"] for r in query(db_path, "SELECT template FROM outbox ORDER BY id")]


def linked(client):
    hold(client)
    assert create_link(client).status_code == 200


def test_nudge_and_last_call_fire_once(client, db_path, clock):
    linked(client)
    clock.advance(minutes=4)
    assert run_tick(db_path, clock())["nudges"] == 0
    clock.advance(minutes=1)
    assert run_tick(db_path, clock())["nudges"] == 1
    assert run_tick(db_path, clock())["nudges"] == 0
    assert "11 minute" in query(db_path, "SELECT text FROM outbox ORDER BY id DESC")[0]["text"]
    clock.advance(minutes=5)
    assert run_tick(db_path, clock())["last_calls"] == 1
    assert run_tick(db_path, clock())["last_calls"] == 0
    assert sent(db_path) == ["seat_held", "payment_nudge", "last_call"]


def test_late_tick_sends_only_last_call(client, db_path, clock):
    linked(client)
    clock.advance(minutes=12)
    assert run_tick(db_path, clock()) == {"released": 0, "nudges": 0, "last_calls": 1, "confirmed": 0}
    run_tick(db_path, clock())
    assert sent(db_path) == ["seat_held", "last_call"]


def test_release_frees_seat_and_repeats_change_nothing(client, db_path, clock):
    linked(client)
    clock.advance(minutes=16)
    assert run_tick(db_path, clock())["released"] == 1
    assert first_seat(db_path)["status"] == "free"
    assert query(db_path, "SELECT status FROM leads")[0]["status"] == "released"

    def snapshot():
        return [[tuple(r) for r in query(db_path, f"SELECT * FROM {t}")]
                for t in ("seats", "leads", "payments", "outbox", "actions", "events")]

    before = snapshot()
    assert not any(run_tick(db_path, clock()).values())
    assert snapshot() == before
    assert sent(db_path) == ["seat_held", "seat_released"]


def test_reclaiming_before_tick_still_notifies_old_lead(client, db_path, clock):
    hold(client)
    clock.advance(minutes=16)
    assert hold(client, phone="919999999999")["seat_no"] == 1
    assert sent(db_path) == ["seat_held", "seat_released", "seat_held"]


def test_paid_lead_gets_one_confirmation_and_no_nudges(client, db_path, clock):
    linked(client)
    body = build_payload(payments(db_path)[0])
    send(client, body)
    send(client, body)
    for minutes in (6, 6, 20):
        clock.advance(minutes=minutes)
        run_tick(db_path, clock())
    assert sent(db_path) == ["seat_held", "seat_confirmed"]
    assert first_seat(db_path)["status"] == "sold"


def test_admin_tick_needs_dashboard_key(client, clock):
    assert client.post("/admin/tick").status_code == 401
    assert client.post("/admin/tick", headers=KEY).status_code == 401
    assert client.post("/admin/tick", headers=DASH).json()["released"] == 0
    assert client.post("/admin/tick", auth=("owner", "dash-test")).status_code == 200
