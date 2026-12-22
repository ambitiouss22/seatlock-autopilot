"""SEATLOCK_OFFLINE=1 is a hard switch for the whole server process."""
import httpx
import pytest

from brain import kipps_contacts
from tests.test_payments import create_link
from tests.test_tools import client, db_path, hold, query  # noqa: F401 (fixtures)

URL = "https://kipps.example/hooks/abc123-secret-path"
HOOK_KEY = "hook-key-9f8e7d6c5b4a"
DASH = {"X-Dashboard-Key": "dash-test"}


@pytest.fixture
def outbound(monkeypatch):
    """Webhook settings on; records every request to a host other than the app's own test client."""
    monkeypatch.setenv("KIPPS_WEBHOOK_URL", URL)
    monkeypatch.setenv("KIPPS_WEBHOOK_KEY", HOOK_KEY)
    hosts: list[str] = []
    sync_send, async_send = httpx.Client.send, httpx.AsyncClient.send

    def spy_sync(self, request, **kwargs):
        if request.url.host != "testserver":
            hosts.append(request.url.host)
        return sync_send(self, request, **kwargs)

    async def spy_async(self, request, **kwargs):
        if request.url.host != "testserver":
            hosts.append(request.url.host)
        return await async_send(self, request, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", spy_sync)
    monkeypatch.setattr(httpx.AsyncClient, "send", spy_async)
    # Never the real network: anything that gets this far is answered here.
    monkeypatch.setattr(kipps_contacts, "TRANSPORT",
                        httpx.MockTransport(lambda request: httpx.Response(200)))
    return hosts


def full_flow(client, clock):
    """A hold, a payment link, a nudge, then a release at expiry."""
    assert hold(client)["status"] == "held"
    assert create_link(client).status_code == 200
    clock.advance(minutes=6)
    assert client.post("/admin/tick", headers=DASH).json()["nudges"] == 1
    clock.advance(minutes=12)
    assert client.post("/admin/tick", headers=DASH).json()["released"] == 1
    kipps_contacts.wait_idle()


@pytest.mark.parametrize("value", ["1", "true", "TRUE", " True "])
def test_offline_switch_stops_every_call(monkeypatch, outbound, db_path, clock, value):
    monkeypatch.setenv("SEATLOCK_OFFLINE", value)
    from fastapi.testclient import TestClient

    from brain.main import app
    with TestClient(app) as client:  # starting the app is what flips the switch
        assert not kipps_contacts.enabled()
        full_flow(client, clock)
        assert client.get("/api/stats", headers=DASH).json()["kipps_synced"] == 0
    assert outbound == []
    assert not query(db_path, "SELECT 1 FROM events WHERE action LIKE 'kipps_%'")


@pytest.mark.parametrize("value", ["", "0", "no"])
def test_without_the_switch_the_same_flow_does_sync(monkeypatch, outbound, db_path, clock, value):
    """The control: the tripwire does see calls when the switch is not on."""
    monkeypatch.setenv("SEATLOCK_OFFLINE", value)
    from fastapi.testclient import TestClient

    from brain.main import app
    with TestClient(app) as client:
        assert kipps_contacts.enabled()
        full_flow(client, clock)
    assert outbound == ["kipps.example"] * 4  # held, link_sent, nudged, released
