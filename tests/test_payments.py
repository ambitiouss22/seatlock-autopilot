import hashlib
import hmac
import json

import pytest

from scripts.simulate_webhook import build_payload
from tests.test_tools import KEY, client, db_path, hold, query  # noqa: F401 (fixtures)

SECRET = "whsec-test"
PHONE = "919876543210"


@pytest.fixture(autouse=True)
def payment_env(monkeypatch):
    # Set everything, so a local .env can't change results or cause network calls.
    monkeypatch.setenv("KIPPS_MOCK", "1")
    monkeypatch.setenv("RAZORPAY_KEY_ID", "")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "")
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", SECRET)


def create_link(client, phone=PHONE):
    return client.post("/tools/create_payment_link", headers=KEY, json={"phone": phone})


def payments(db_path):
    return query(db_path, "SELECT * FROM payments ORDER BY id")


def first_seat(db_path):
    return query(db_path, "SELECT * FROM seats WHERE slot = 'slot-1' AND seat_no = 1")[0]


def send(client, body, event_id="evt_1", secret=SECRET):
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    headers = {"X-Razorpay-Signature": signature, "X-Razorpay-Event-Id": event_id}
    return client.post("/webhooks/razorpay", content=body, headers=headers)


@pytest.fixture
def paid_body(client, db_path):
    """A held seat with a link, and the webhook body that pays it."""
    hold(client)
    assert create_link(client).status_code == 200
    return build_payload(payments(db_path)[0])


def expire(db_path):
    query(db_path, "UPDATE seats SET hold_expires_at = datetime('now', '-1 second') WHERE status = 'held'")


def test_link_needs_active_hold(client, db_path):
    assert create_link(client).status_code == 404
    hold(client)
    expire(db_path)
    assert create_link(client).status_code == 404
    assert payments(db_path) == []


def test_link_is_reused_and_matches_hold(client, db_path):
    hold(client)
    query(db_path, "UPDATE seats SET hold_expires_at = datetime('now', '+1 minute') WHERE status = 'held'")
    first = create_link(client).json()
    extended = first_seat(db_path)["hold_expires_at"]
    assert create_link(client).json() == first
    assert first_seat(db_path)["hold_expires_at"] == extended
    assert first["expires_at"] == extended.replace(" ", "T") + "Z"
    minutes = query(db_path, "SELECT (julianday(hold_expires_at) - julianday('now')) * 1440 FROM payments")[0][0]
    assert 15 < minutes <= 16
    [payment] = payments(db_path)
    assert payment["status"] == "created"
    assert payment["short_url"] == first["short_url"]


def test_link_failure_restores_hold(client, db_path, monkeypatch):
    def boom(**kwargs):
        raise RuntimeError("down")

    monkeypatch.setattr("brain.payments.create_payment_link", boom)
    held = hold(client)
    assert create_link(client).status_code == 502
    assert first_seat(db_path)["hold_expires_at"].replace(" ", "T") + "Z" == held["hold_expires_at"]
    assert payments(db_path) == []


@pytest.mark.parametrize("secret", ["wrong", ""])
def test_bad_signature(client, db_path, paid_body, secret):
    assert send(client, paid_body, secret=secret).status_code == 400
    assert first_seat(db_path)["status"] == "held"
    assert payments(db_path)[0]["status"] == "created"


def test_valid_webhook_sells_seat(client, db_path, paid_body):
    response = send(client, paid_body)
    assert (response.status_code, response.json()) == (200, {"status": "paid"})
    assert first_seat(db_path)["status"] == "sold"
    assert payments(db_path)[0]["status"] == "paid"


def test_replay_sells_once(client, db_path, paid_body):
    send(client, paid_body)
    before = [tuple(r) for r in payments(db_path)], tuple(first_seat(db_path))
    for event_id, outcome in (("evt_1", "duplicate"), ("evt_2", "already_processed")):
        response = send(client, paid_body, event_id=event_id)
        assert (response.status_code, response.json()) == (200, {"status": outcome})
    assert ([tuple(r) for r in payments(db_path)], tuple(first_seat(db_path))) == before
    assert query(db_path, "SELECT COUNT(*) FROM seats WHERE status = 'sold'")[0][0] == 1


@pytest.mark.parametrize("new_holder_paid", [False, True])
def test_late_payment_on_reassigned_seat(client, db_path, paid_body, new_holder_paid):
    expire(db_path)
    hold(client, phone="919999999999")
    if new_holder_paid:
        create_link(client, "919999999999")
        send(client, build_payload(payments(db_path)[1]), event_id="evt_other")
    before = tuple(first_seat(db_path))

    assert send(client, paid_body).json() == {"status": "needs_refund"}
    assert payments(db_path)[0]["status"] == "needs_refund"
    assert tuple(first_seat(db_path)) == before
    logged = query(db_path, "SELECT payload FROM events WHERE action = 'razorpay_webhook'")
    assert json.loads(logged[-1]["payload"])["outcome"] == "needs_refund"


@pytest.mark.parametrize(
    "release",
    [None, "UPDATE seats SET status = 'free', lead_id = NULL, hold_expires_at = NULL"],
)
def test_late_payment_on_free_seat_sells(client, db_path, paid_body, release):
    expire(db_path)
    if release:
        query(db_path, release)
    assert send(client, paid_body).json() == {"status": "paid"}
    assert first_seat(db_path)["status"] == "sold"


def test_wrong_amount_and_other_events_change_nothing(client, db_path, paid_body):
    event = json.loads(paid_body)
    event["payload"]["payment_link"]["entity"]["amount_paid"] = 1
    assert send(client, json.dumps(event).encode()).json() == {"status": "amount_mismatch"}
    event["event"] = "payment_link.expired"
    assert send(client, json.dumps(event).encode()).json() == {"status": "ignored"}
    assert send(client, b"not json").status_code == 400
    assert first_seat(db_path)["status"] == "held"
    assert payments(db_path)[0]["status"] == "created"
