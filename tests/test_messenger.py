from brain import templates
from tests.test_tools import KEY, client, db_path, hold, query  # noqa: F401 (fixtures)

VARS = {"seat_no": 1, "slot": "slot-1", "amount": "₹999", "minutes": 5, "url": "u",
        "escalation_id": 1, "summary": "s", "percent": 10}


def test_every_template_renders_in_every_language():
    for name, texts in templates.TEMPLATES.items():
        assert set(texts) == set(templates.LANGS), name
        for lang in templates.LANGS:
            assert templates.render(name, lang, VARS)


def test_hold_sends_message_in_lead_language(client, db_path):
    body = {"phone": "919876543210", "lang": "hi"}
    assert client.post("/tools/set_language", headers=KEY, json=body).status_code == 200
    hold(client)
    hold(client)  # already held: no second message
    [message] = query(db_path, "SELECT * FROM outbox")
    assert (message["template"], message["lang"], message["status"]) == ("seat_held", "hi", "sent")


def test_unconfigured_real_kipps_marks_failed(client, db_path, monkeypatch):
    monkeypatch.setenv("KIPPS_MOCK", "0")
    assert hold(client)["status"] == "held"
    assert query(db_path, "SELECT status FROM outbox")[0]["status"] == "failed"
