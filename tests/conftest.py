import pytest

ENV = {
    "TOOL_KEY": "test-key",
    "RAZORPAY_MOCK": "1",
    "RAZORPAY_KEY_ID": "",
    "RAZORPAY_KEY_SECRET": "",
    "RAZORPAY_WEBHOOK_SECRET": "whsec-test",
    "KIPPS_MOCK": "1",
    "KIPPS_WEBHOOK_URL": "",  # tests that sync turn it on and fake the transport
    "KIPPS_WEBHOOK_KEY": "",
    "KIPPS_BASE_URL": "",
    "KIPPS_AUTH_HEADER": "",
    "KIPPS_API_KEY": "",
    "KIPPS_ORG_ID": "",
    "OWNER_PHONE": "919000000001",
    "DASHBOARD_KEY": "dash-test",
    "DISCOUNT_CAP_PERCENT": "10",
    "TICK_SECONDS": "0",
    "PRECREATE_LINKS": "0",  # tests of pre-creation turn it on
}


@pytest.fixture(autouse=True)
def test_env(monkeypatch, tmp_path):
    # Set everything, so a local .env can't change results or cause network calls.
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    # The simulators switch the Kipps Contacts sync off for the whole process; undo that per test.
    from brain import kipps_contacts
    monkeypatch.setattr(kipps_contacts, "_disabled", False)


@pytest.fixture
def clock():
    """Fake time for every route; advance it with clock.advance(minutes=...)."""
    from brain.clock import FakeClock, get_now
    from brain.main import app

    fake = FakeClock()
    app.dependency_overrides[get_now] = fake
    yield fake
    app.dependency_overrides.pop(get_now, None)
