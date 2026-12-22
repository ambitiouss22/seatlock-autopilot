import pytest

from scripts.simulate_webhook import build_payload
from tests.test_payments import PHONE, create_link, first_seat, payments, send
from tests.test_tools import KEY, client, db_path, hold, query  # noqa: F401 (fixtures)

OWNER = "919000000001"


def post(client, tool, **body):
    return client.post(f"/tools/{tool}", headers=KEY, json=body)


def discount(client, percent, phone=PHONE):
    return post(client, "request_discount", phone=phone, percent=percent)


def reply(client, text, sender=OWNER):
    return post(client, "owner_reply", from_phone=sender, text=text)


def escalations(db_path):
    return query(db_path, "SELECT * FROM escalations ORDER BY id")


def templates_sent(db_path):
    return [r["template"] for r in query(db_path, "SELECT template FROM outbox ORDER BY id")]


def test_discount_within_cap_replaces_link_and_extends_once(client, db_path, clock):
    hold(client)
    full = create_link(client).json()
    clock.advance(minutes=3)
    first = discount(client, 10).json()
    assert (first["status"], first["amount_paise"]) == ("approved", 44910)
    expiry = first_seat(db_path)["hold_expires_at"]
    clock.advance(minutes=3)
    again = discount(client, 5).json()
    assert again["short_url"] == first["short_url"] != full["short_url"]
    assert first_seat(db_path)["hold_expires_at"] == expiry
    assert [p["status"] for p in payments(db_path)] == ["superseded", "created"]
    assert escalations(db_path) == []


def test_paying_a_replaced_link_is_not_ignored(client, db_path, clock):
    hold(client)
    create_link(client)
    discount(client, 10)
    old, new = payments(db_path)
    assert send(client, build_payload(old)).json() == {"status": "paid"}
    assert send(client, build_payload(new), event_id="evt_2").json() == {"status": "needs_refund"}
    assert [e["reason"] for e in escalations(db_path)] == ["needs_refund"]


def test_above_cap_escalates_once(client, db_path, clock):
    hold(client)
    first = discount(client, 25).json()
    assert first["status"] == "pending_owner_approval"
    assert discount(client, 30).json() == first
    assert len(escalations(db_path)) == 1
    message = query(db_path, "SELECT * FROM outbox WHERE template = 'owner_approval_request'")
    assert len(message) == 1 and message[0]["to_phone"] == OWNER and message[0]["lead_id"] is None
    assert f"APPROVE {first['escalation_id']}" in message[0]["text"]


def test_owner_approve_is_idempotent(client, db_path, clock):
    hold(client)
    create_link(client)
    discount(client, 10)  # the auto discount does not block the owner's bigger one
    number = discount(client, 25).json()["escalation_id"]
    assert reply(client, f"approve {number}").json()["lead_update"] == "link_sent"
    assert payments(db_path)[-1]["amount_paise"] == 37425
    before = [tuple(r) for r in payments(db_path)], templates_sent(db_path)
    assert reply(client, f"APPROVE {number}").json() == {"status": "already_decided", "decision": "approved"}
    assert reply(client, f"REJECT {number}").json()["decision"] == "approved"
    assert ([tuple(r) for r in payments(db_path)], templates_sent(db_path)) == before
    assert templates_sent(db_path).count("discount_approved") == 1


def test_owner_reject_sends_polite_message_once(client, db_path, clock):
    hold(client)
    number = discount(client, 25).json()["escalation_id"]
    assert reply(client, f"REJECT {number}").json()["status"] == "rejected"
    reply(client, f"REJECT {number}")
    assert templates_sent(db_path).count("discount_rejected") == 1
    assert payments(db_path) == []


def test_approval_after_expiry_holds_a_seat_again(client, db_path, clock):
    hold(client)
    number = discount(client, 25).json()["escalation_id"]
    clock.advance(minutes=30)
    assert reply(client, f"APPROVE {number}").json()["lead_update"] == "link_sent"
    assert first_seat(db_path)["status"] == "held"


def test_approval_when_sold_out(client, db_path, clock):
    hold(client)
    number = discount(client, 25).json()["escalation_id"]
    clock.advance(minutes=30)
    query(db_path, "UPDATE seats SET status = 'sold' WHERE slot = 'slot-1'")
    assert reply(client, f"APPROVE {number}").json()["lead_update"] == "sold_out"
    assert templates_sent(db_path)[-1] == "sold_out"


def test_non_owner_and_bad_commands_rejected(client, db_path, clock):
    hold(client)
    number = discount(client, 25).json()["escalation_id"]
    assert reply(client, f"APPROVE {number}", sender=PHONE).status_code == 403
    assert reply(client, "yes please").status_code == 422
    assert reply(client, "APPROVE 999").status_code == 404
    assert escalations(db_path)[0]["status"] == "pending"


def test_objections_strategy_and_escalation(client, db_path, clock):
    first = post(client, "log_objection", phone=PHONE, type="price", text="too costly").json()
    assert first["allowed_discount_percent"] == 10 and first["escalation_ids"] == []
    post(client, "log_objection", phone=PHONE, type="time", text="busy")
    third = post(client, "log_objection", phone=PHONE, type="think", text="hmm").json()
    assert len(third["escalation_ids"]) == 1
    post(client, "log_objection", phone=PHONE, type="other", text="again")
    angry = post(client, "log_objection", phone=PHONE, type="other", text="!!", angry=True).json()
    assert len(angry["escalation_ids"]) == 1
    assert [e["reason"] for e in escalations(db_path)] == ["repeated_objections", "angry"]


def test_lead_status_follows_the_lead(client, db_path, clock):
    def status():
        return client.get("/tools/lead_status", headers=KEY, params={"phone": PHONE}).json()

    assert status()["stage"] == "new"
    hold(client)
    assert (status()["stage"], status()["minutes_left"]) == ("held", 16)
    create_link(client)
    assert status()["stage"] == "link_sent"
    assert post(client, "lead_status", phone=PHONE).json() == status()
    clock.advance(minutes=20)
    assert status()["stage"] == "released"
    hold(client)
    create_link(client)
    send(client, build_payload(payments(db_path)[-1]))
    assert (status()["stage"], status()["payment"]["status"]) == ("paid", "paid")


def test_failed_approval_can_be_retried(client, db_path, clock, monkeypatch):
    def boom(**kwargs):
        raise RuntimeError("down")

    hold(client)
    number = discount(client, 25).json()["escalation_id"]
    with monkeypatch.context() as patch:
        patch.setattr("brain.payments.create_payment_link", boom)
        assert reply(client, f"APPROVE {number}").status_code == 502
    assert escalations(db_path)[0]["status"] == "pending"
    assert reply(client, f"APPROVE {number}").json()["lead_update"] == "link_sent"


@pytest.mark.parametrize("decision, template", [("APPROVE", "special_approved"),
                                                ("REJECT", "special_rejected")])
def test_special_request_goes_to_the_owner(client, db_path, decision, template):
    hold(client)
    body = {"phone": PHONE, "type": "special_request", "text": "bridal trial next week?"}
    asked = client.post("/tools/log_objection", headers=KEY, json=body).json()
    [number] = asked["escalation_ids"]
    reply = {"from_phone": "919000000001", "text": f"{decision} {number}"}
    assert client.post("/tools/owner_reply", headers=KEY, json=reply).status_code == 200
    sent = [row["template"] for row in query(db_path, "SELECT template FROM outbox ORDER BY id")]
    assert sent == ["seat_held", "owner_approval_request", template]


@pytest.mark.parametrize("sent, expected", [
    ("  Mehenga ", "price"), ("EXPENSIVE", "price"), ("costly", "price"),
    ("timing", "time"), ("Late", "time"), ("schedule", "time"),
    ("sochna", "think"), ("later", "think"), ("soch", "think"),
    ("genuine", "trust"), ("fake", "trust"),
    ("bridal", "special_request"), ("group", "special_request"), ("party", "special_request"),
    ("banana", "other"), ("", "other"), (None, "other"), (42, "other"),
])
def test_log_objection_maps_type_synonyms(client, sent, expected):
    resp = post(client, "log_objection", phone=PHONE, type=sent, text="x")
    assert resp.status_code == 200
    assert resp.json()["type"] == expected
    assert resp.json()["message"]


@pytest.mark.parametrize("angry, escalated", [
    (True, True), ("true", True), ("Yes", True), (1, True), ("1", True),
    (False, False), ("false", False), ("no", False), (0, False), (None, False), ("maybe", False),
])
def test_log_objection_accepts_loose_angry(client, db_path, angry, escalated):
    resp = post(client, "log_objection", phone=PHONE, type="other", text="x", angry=angry)
    assert resp.status_code == 200
    assert bool(resp.json()["escalation_ids"]) is escalated


def test_log_objection_text_and_angry_are_optional(client, db_path):
    resp = post(client, "log_objection", phone=PHONE, type="price")
    assert resp.status_code == 200 and resp.json()["ok"] is True
    assert resp.json()["allowed_discount_percent"] > 0
    assert query(db_path, "SELECT text FROM objections")[0]["text"] == ""
    assert query(db_path, "SELECT 1 FROM events WHERE action = 'log_objection'")


def test_log_objection_normalises_phone(client, db_path):
    post(client, "log_objection", phone="+91 98765-43210", type="price")
    post(client, "log_objection", phone="9876543210", type="time")
    assert query(db_path, "SELECT phone FROM leads")[0]["phone"] == "919876543210"
    assert len(query(db_path, "SELECT * FROM leads")) == 1


@pytest.mark.parametrize("body", [{"type": "price"}, {"phone": "12"}, {"phone": None}])
def test_log_objection_bad_input_is_200_with_error(client, body):
    resp = post(client, "log_objection", **body)
    assert resp.status_code == 200
    assert resp.json()["error"] and resp.json()["message"]


def test_log_objection_non_json_body_is_200(client):
    resp = client.post("/tools/log_objection", headers=KEY, content="not json")
    assert resp.status_code == 200 and resp.json()["error"] == "invalid_body"
