import asyncio
import json
import logging

import httpx
import pytest

from brain import kipps_contacts
from brain.kipps_contacts import build_payload, sync_contact, wait_idle
from scripts.simulate_webhook import build_payload as razorpay_body
from tests.test_payments import PHONE, create_link, expire, payments, send
from tests.test_tools import KEY, client, db_path, hold, query  # noqa: F401 (fixtures)

URL = "https://kipps.example/hooks/abc123-secret-path"
HOOK_KEY = "hook-key-9f8e7d6c5b4a"
DASH = {"X-Dashboard-Key": "dash-test"}


@pytest.fixture
def calls(monkeypatch):
    """Sync on, with a fake transport: nothing here can reach the network."""
    monkeypatch.setenv("KIPPS_WEBHOOK_URL", URL)
    monkeypatch.setenv("KIPPS_WEBHOOK_KEY", HOOK_KEY)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(kipps_contacts, "TRANSPORT", httpx.MockTransport(handler))
    return seen


def bodies(calls):
    wait_idle()
    return [json.loads(c.content) for c in calls]


def statuses(calls):
    return [b["booking_status"] for b in bodies(calls)]


def events(db_path, action):
    wait_idle()
    return [json.loads(r["payload"]) for r in
            query(db_path, f"SELECT payload FROM events WHERE action = '{action}'")]


def test_payload_shape_and_auth_header(client, db_path, calls):
    hold(client)
    wait_idle()
    [request] = calls
    assert str(request.url) == URL and request.method == "POST"
    assert request.headers["Authorization"] == f"Api-Key {HOOK_KEY}"
    assert request.headers["Content-Type"] == "application/json"
    assert json.loads(request.content) == {
        "phone": "+919876543210", "first_name": "Guest", "slot": "Sat 11:00 AM",
        "booking_status": "held", "advance_paid": "0", "language": "hinglish"}


def test_every_value_is_a_string():
    payload = build_payload({"phone": "919876543210", "name": "Asha Rao", "lang": "hi"},
                            "paid", {"slot": "Sat", "advance_paid": 299, "extra": 5, "gone": None})
    assert payload["first_name"] == "Asha" and payload["advance_paid"] == "299"
    assert payload["extra"] == "5" and "gone" not in payload
    assert all(isinstance(v, str) for v in payload.values())


def test_booking_status_follows_the_sale(client, db_path, calls, clock):
    hold(client)
    create_link(client)
    clock.advance(minutes=6)
    client.post("/admin/tick", headers=DASH)
    assert send(client, razorpay_body(payments(db_path)[0])).json() == {"status": "paid"}
    assert statuses(calls) == ["held", "link_sent", "nudged", "paid"]
    last = bodies(calls)[-1]
    assert last["advance_paid"] == "499" and last["slot"] == "Sat 11:00 AM"


def test_release_at_expiry(client, db_path, calls, clock):
    hold(client)
    clock.advance(minutes=17)
    client.post("/admin/tick", headers=DASH)
    assert statuses(calls) == ["held", "released"]
    assert bodies(calls)[-1]["slot"] == "Sat 11:00 AM"


def test_escalation_and_refund(client, db_path, calls):
    hold(client)
    asked = client.post("/tools/request_discount", headers=KEY,
                        json={"phone": PHONE, "percent": 30})
    assert asked.json()["status"] == "pending_owner_approval"
    assert statuses(calls) == ["held", "needs_owner"]

    wait_idle()
    calls.clear()
    create_link(client)
    paid_body = razorpay_body(payments(db_path)[0])
    expire(db_path)
    hold(client, phone="919999999999")
    wait_idle()
    calls.clear()
    assert send(client, paid_body).json() == {"status": "needs_refund"}
    assert statuses(calls) == ["refund_due"]  # not also needs_owner
    assert bodies(calls)[0]["phone"] == "+919876543210"


def test_no_env_means_no_calls(client, db_path, monkeypatch):
    def refuse(request):
        raise AssertionError("a network call was made")

    monkeypatch.setattr(kipps_contacts, "TRANSPORT", httpx.MockTransport(refuse))
    assert not kipps_contacts.enabled()
    hold(client)
    create_link(client)
    assert asyncio.run(sync_contact({"phone": PHONE}, "held")) is False
    wait_idle()
    assert not query(db_path, "SELECT 1 FROM events WHERE action LIKE 'kipps_%'")
    assert client.get("/api/stats", headers=DASH).json()["kipps_synced"] == 0


def test_only_one_setting_is_not_enough(client, db_path, monkeypatch, calls):
    monkeypatch.setenv("KIPPS_WEBHOOK_KEY", "")
    hold(client)
    wait_idle()
    assert calls == []


@pytest.mark.parametrize("failure, action, extra", [
    (httpx.ConnectError("boom " + URL), "kipps_sync_failed", {"error": "ConnectError"}),
    (httpx.ReadTimeout("slow"), "kipps_sync_failed", {"error": "ReadTimeout"}),
    (httpx.Response(401), "kipps_sync_refused", {"code": 401}),
    (httpx.Response(500), "kipps_sync_refused", {"code": 500}),
])
def test_errors_are_swallowed_and_logged(client, db_path, monkeypatch, failure, action, extra):
    monkeypatch.setenv("KIPPS_WEBHOOK_URL", URL)
    monkeypatch.setenv("KIPPS_WEBHOOK_KEY", HOOK_KEY)

    def handler(request):
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(kipps_contacts, "TRANSPORT", httpx.MockTransport(handler))
    assert hold(client)["status"] == "held"  # the sale is not affected
    [logged] = events(db_path, action)
    assert extra.items() <= logged.items()
    assert client.get("/api/stats", headers=DASH).json()["kipps_synced"] == 0


def test_sync_contact_never_raises(monkeypatch):
    monkeypatch.setenv("KIPPS_WEBHOOK_URL", URL)
    monkeypatch.setenv("KIPPS_WEBHOOK_KEY", HOOK_KEY)
    monkeypatch.setattr(kipps_contacts, "TRANSPORT", httpx.MockTransport(
        lambda request: (_ for _ in ()).throw(RuntimeError("x"))))
    assert asyncio.run(sync_contact({"phone": PHONE}, "held")) is False
    assert asyncio.run(sync_contact({}, "held")) is False  # not even a phone


def test_key_and_url_never_appear_in_logs(client, db_path, calls, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    hold(client)
    monkeypatch.setattr(kipps_contacts, "TRANSPORT", httpx.MockTransport(
        lambda request: httpx.Response(401, text=f"bad {HOOK_KEY} at {URL}")))
    hold(client, phone="919999999999")
    wait_idle()
    stored = json.dumps([tuple(r) for r in query(db_path, "SELECT * FROM events")]
                        + [tuple(r) for r in query(db_path, "SELECT * FROM outbox")])
    stats = client.get("/api/stats", headers=DASH).text
    for secret in (HOOK_KEY, URL, "abc123-secret-path"):
        assert secret not in caplog.text and secret not in stored and secret not in stats


def test_dashboard_counts_and_words_the_sync(client, db_path, calls):
    hold(client)
    create_link(client)
    wait_idle()
    data = client.get("/api/stats", headers=DASH).json()
    assert data["kipps_synced"] == 2
    texts = [e["text"] for e in data["events"]]
    assert "Synced Lead •••3210 to Kipps Contacts (link_sent)" in texts
    assert "Synced Lead •••3210 to Kipps Contacts (held)" in texts


def test_refusal_reads_as_a_sentence(client, db_path, monkeypatch):
    monkeypatch.setenv("KIPPS_WEBHOOK_URL", URL)
    monkeypatch.setenv("KIPPS_WEBHOOK_KEY", HOOK_KEY)
    monkeypatch.setattr(kipps_contacts, "TRANSPORT",
                        httpx.MockTransport(lambda request: httpx.Response(403)))
    hold(client)
    wait_idle()
    texts = [e["text"] for e in client.get("/api/stats", headers=DASH).json()["events"]]
    assert "Kipps Contacts sync refused (403)" in texts
