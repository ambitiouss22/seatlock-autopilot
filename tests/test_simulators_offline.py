"""The simulators and the demo loader must never reach Kipps, even with the webhook settings set."""
import sys

import httpx
import pytest

from brain import kipps_contacts
from scripts import load_demo_data, sim, simulate_personas
from tests.test_tools import query

URL = "https://kipps.example/hooks/abc123-secret-path"
HOOK_KEY = "hook-key-9f8e7d6c5b4a"
# The app's own test client talks to this host, in memory. Anything else would be a real request.
IN_MEMORY = "testserver"


@pytest.fixture
def tripwire(monkeypatch):
    """Webhook settings on, and a record of every outgoing HTTP request to another host."""
    monkeypatch.setenv("KIPPS_WEBHOOK_URL", URL)
    monkeypatch.setenv("KIPPS_WEBHOOK_KEY", HOOK_KEY)
    # The simulators overwrite os.environ; conftest's monkeypatch has recorded and restores it.
    # Their own blank settings are removed here, so only the off switch can stop a call.
    monkeypatch.setitem(sim.ENV, "KIPPS_WEBHOOK_URL", URL)
    monkeypatch.setitem(sim.ENV, "KIPPS_WEBHOOK_KEY", HOOK_KEY)
    outside: list[str] = []
    sync_send, async_send = httpx.Client.send, httpx.AsyncClient.send

    def spy_sync(self, request, **kwargs):
        if request.url.host != IN_MEMORY:
            outside.append(request.url.host)
        return sync_send(self, request, **kwargs)

    async def spy_async(self, request, **kwargs):
        if request.url.host != IN_MEMORY:
            outside.append(request.url.host)
        return await async_send(self, request, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", spy_sync)
    monkeypatch.setattr(httpx.AsyncClient, "send", spy_async)
    monkeypatch.setattr(kipps_contacts, "TRANSPORT", httpx.MockTransport(
        lambda request: outside.append(request.url.host) or httpx.Response(500)))
    assert kipps_contacts.enabled()  # the switch is what stops it, not missing settings
    return outside


def kipps_events(db_path):
    kipps_contacts.wait_idle()
    return query(db_path, "SELECT 1 FROM events WHERE action LIKE 'kipps_%'")


def test_persona_simulator_makes_no_kipps_calls(tripwire, tmp_path, monkeypatch, capsys):
    db = str(tmp_path / "personas.db")
    monkeypatch.setattr(sys, "argv", ["simulate_personas.py", "--db", db])
    simulate_personas.main()
    assert "Conversion" in capsys.readouterr().out  # it really ran
    assert kipps_contacts._disabled and not kipps_contacts.enabled()
    assert tripwire == []
    assert kipps_events(db) == []


def test_demo_loader_makes_no_kipps_calls(tripwire, tmp_path):
    path = tmp_path / "demo-offline.db"
    load_demo_data.load(path)
    assert kipps_contacts._disabled and not kipps_contacts.enabled()
    assert tripwire == []
    assert kipps_events(str(path)) == []


def test_off_switch_beats_the_settings(tripwire, db_path_with_lead):
    conn, lead_id = db_path_with_lead
    kipps_contacts.disable()
    assert not kipps_contacts.enabled()
    kipps_contacts.notify(conn, "held", lead_id=lead_id)
    kipps_contacts.wait_idle()
    assert tripwire == []


@pytest.fixture
def db_path_with_lead(tmp_path, monkeypatch):
    from brain.db import connect
    from db.seed import seed

    monkeypatch.setenv("DB_PATH", str(tmp_path / "switch.db"))
    conn = connect()
    seed(conn)
    lead_id = conn.execute("INSERT INTO leads (phone) VALUES ('919876543210') RETURNING id"
                           ).fetchall()[0][0]
    yield conn, lead_id
    conn.close()
