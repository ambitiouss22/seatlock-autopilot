import pytest

from scripts.simulate_webhook import build_payload
from tests.test_payments import PHONE, create_link, payments, send
from tests.test_tools import client, db_path, hold, query  # noqa: F401 (fixtures)

DASH = {"X-Dashboard-Key": "dash-test"}


@pytest.mark.parametrize("path", ["/api/stats", "/dashboard"])
def test_dashboard_auth(client, monkeypatch, path):
    refused = client.get(path)
    assert refused.status_code == 401 and refused.headers["www-authenticate"].startswith("Basic")
    assert client.get(path, headers={"X-Dashboard-Key": "wrong"}).status_code == 401
    assert client.get(path, auth=("x", "wrong")).status_code == 401
    assert client.get(path, params={"key": "dash-test"}).status_code == 401
    assert client.get(path, headers=DASH).status_code == 200
    assert client.get(path, auth=("x", "dash-test")).status_code == 200
    monkeypatch.setenv("DASHBOARD_KEY", "")
    assert client.get(path, headers={"X-Dashboard-Key": ""}).status_code == 401


def test_stats_counts_and_masking(client, db_path, clock):
    hold(client)
    create_link(client)
    clock.advance(minutes=6)
    client.post("/admin/tick", headers=DASH)
    send(client, build_payload(payments(db_path)[0]))
    response = client.get("/api/stats", headers=DASH)
    data = response.json()
    assert data["funnel"] == {"leads": 1, "held": 1, "link_sent": 1, "paid": 1}
    assert data["revenue_paise"] == 49900 and data["nudge_recoveries"] == 1
    names = [s["name"] for s in data["slots"]]
    assert names[:5] == ["Mon 11:00 AM", "Mon 2:00 PM", "Mon 5:00 PM", "Mon 7:00 PM", "Tue 11:00 AM"]
    assert names[-4:] == ["Fri 7:00 PM", "Sat 11:00 AM", "Sat 4:00 PM", "Sun 11:00 AM"]
    assert next(s for s in data["slots"] if s["slot"] == "slot-1") == {
        "slot": "slot-1", "name": "Sat 11:00 AM", "free": 5, "held": 0, "sold": 1}
    assert {m["template"] for m in data["outbox"]} == {"seat_held", "payment_nudge", "seat_confirmed"}
    assert PHONE not in response.text


def test_dashboard_is_self_contained(client):
    page = client.get("/dashboard", headers=DASH).text
    assert "http://" not in page and "https://" not in page and "innerHTML" not in page


def test_events_read_as_sentences(client, db_path, clock):
    hold(client)
    create_link(client)
    send(client, build_payload(payments(db_path)[0]))
    clock.advance(minutes=1)
    client.post("/tools/check_availability")  # no key
    texts = [e["text"] for e in client.get("/api/stats", headers=DASH).json()["events"]]
    assert "Lead •••3210 paid ₹499" in texts
    assert "Lead •••3210 is holding chair 1 (Sat 11:00 AM)" in texts
    assert "Availability check refused (error 401)" in texts
    assert not any(PHONE in text for text in texts)


def test_released_seat_sentence(client, clock):
    hold(client)
    clock.advance(minutes=16)
    client.post("/admin/tick", headers=DASH)
    texts = [e["text"] for e in client.get("/api/stats", headers=DASH).json()["events"]]
    assert "Chair 1 released - hold expired (Sat 11:00 AM)" in texts


def test_escalations_read_as_sentences(client, db_path):
    hold(client)

    def post(tool, **body):
        client.post(f"/tools/{tool}", headers={"X-Tool-Key": "test-key"},
                    json={"phone": PHONE, **body}).raise_for_status()

    post("request_discount", percent=30)
    post("log_objection", type="trust", text="scam?", angry=True)
    post("log_objection", type="time", text="later")
    post("log_objection", type="think", text="let me think")
    data = client.get("/api/stats", headers=DASH).json()
    assert {e["text"] for e in data["escalations"]} == {
        "Lead •••3210 asks for 30% off the advance - owner reply needed",
        "Angry lead •••3210 - owner reply needed",
        "3 objections, no payment: •••3210",
    }


def test_refund_escalation_sentence(client, db_path, clock):
    hold(client)
    create_link(client)
    clock.advance(minutes=20)
    query(db_path, "UPDATE seats SET status = 'sold' WHERE slot = 'slot-1' AND seat_no = 1")
    send(client, build_payload(payments(db_path)[0]))
    data = client.get("/api/stats", headers=DASH).json()
    assert [e["text"] for e in data["escalations"]] == ["Refund needed: ₹499 to •••3210"]
