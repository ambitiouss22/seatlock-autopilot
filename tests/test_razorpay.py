import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from brain.clock import stamp
from tests.test_payments import create_link, payments
from tests.test_tools import client, db_path, hold, query  # noqa: F401 (fixtures)

SECRET = "very-secret-value"


@pytest.fixture
def razorpay_api(monkeypatch):
    """A fake Razorpay. Queue an exception or (status, body) in replies to override it."""
    monkeypatch.setenv("RAZORPAY_MOCK", "0")
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_abc")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", SECRET)
    api = SimpleNamespace(links=[], sent=[], replies={"GET": [], "POST": []})

    def create(body):
        link = {**body, "id": f"plink_{len(api.links)}", "status": "created",
                "short_url": f"https://rzp.io/i/{len(api.links)}"}
        api.links.append(link)
        return link

    def send(adapter, request, timeout=None, **kwargs):
        api.sent.append((request, timeout))
        queued = api.replies[request.method]
        reply = queued.pop(0) if queued else None
        if isinstance(reply, Exception):
            raise reply
        if reply is None and request.method == "GET":
            wanted = parse_qs(urlsplit(request.url).query)["reference_id"][0]
            reply = 200, {"payment_links": [l for l in api.links if l["reference_id"] == wanted]}
        elif reply is None:
            reply = 200, create(json.loads(request.body))
        response = requests.Response()
        response.status_code, body = reply
        response._content = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        response.request, response.url = request, request.url
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    api.create = create
    api.methods = lambda: [request.method for request, _ in api.sent]
    return api


def failure(db_path):
    [event] = query(db_path, "SELECT payload FROM events WHERE action = 'payment_link_failed'")
    payload = json.loads(event["payload"])
    payload.pop("seat_id")
    return payload


def test_looks_up_then_creates_a_standard_link(client, razorpay_api):
    hold(client)
    assert create_link(client).status_code == 200
    assert razorpay_api.methods() == ["GET", "POST"]
    request, timeout = razorpay_api.sent[1]
    assert "upi_link" not in json.loads(request.body) and timeout == (5, 40)
    assert len(json.loads(request.body)["reference_id"]) <= 40


def test_http_error_is_recorded_without_keys(client, db_path, razorpay_api, caplog):
    razorpay_api.replies["POST"].append(
        (401, {"error": {"code": "BAD_REQUEST_ERROR", "description": "Authentication failed"}}))
    hold(client)
    with caplog.at_level(logging.ERROR, "uvicorn.error"):
        assert create_link(client).status_code == 502
    assert failure(db_path) == {"error": "BadRequestError", "http_status": 401,
                                "code": "BAD_REQUEST_ERROR", "description": "Authentication failed"}
    assert "Authentication failed" in caplog.text and "401" in caplog.text
    assert SECRET not in caplog.text and "Basic " not in caplog.text


def test_non_json_error_keeps_the_status(client, db_path, razorpay_api):
    razorpay_api.replies["POST"].append((503, "<html>unavailable</html>"))
    hold(client)
    assert create_link(client).status_code == 502
    assert failure(db_path)["http_status"] == 503


@pytest.mark.parametrize("error", [requests.exceptions.ConnectTimeout,
                                   requests.exceptions.ConnectionError])
def test_connection_errors_are_retried_once(client, db_path, razorpay_api, error):
    razorpay_api.replies["GET"].extend([error(), error()])
    hold(client)
    assert create_link(client).status_code == 502
    assert razorpay_api.methods() == ["GET", "GET"]
    assert failure(db_path) == {"error": error.__name__}
    assert payments(db_path) == []


def test_one_connection_error_still_gives_a_link(client, db_path, razorpay_api):
    razorpay_api.replies["POST"].append(requests.exceptions.ConnectionError())
    hold(client)
    assert create_link(client).status_code == 200
    assert razorpay_api.methods() == ["GET", "POST", "GET", "POST"]
    assert len(payments(db_path)) == 1


def test_read_timeout_is_not_retried(client, db_path, razorpay_api):
    razorpay_api.replies["POST"].append(requests.exceptions.ReadTimeout())
    hold(client)
    assert create_link(client).status_code == 502
    assert razorpay_api.methods() == ["GET", "POST"]
    assert failure(db_path) == {"error": "ReadTimeout"}


def test_next_call_reuses_the_link_a_timeout_left(client, db_path, razorpay_api, clock, monkeypatch):
    """Razorpay creates the link but the answer never arrives."""
    answer = requests.adapters.HTTPAdapter.send

    def lose_the_answer(adapter, request, **kwargs):
        response = answer(adapter, request, **kwargs)
        if request.method == "POST":
            raise requests.exceptions.ReadTimeout()
        return response

    hold(client)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", lose_the_answer)
    assert create_link(client).status_code == 502
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", answer)
    clock.advance(minutes=3)
    second = create_link(client).json()
    assert second["short_url"] == "https://rzp.io/i/0" and len(razorpay_api.links) == 1
    [seat] = query(db_path, "SELECT hold_expires_at FROM seats WHERE status = 'held'")
    expire_by = razorpay_api.links[0]["expire_by"]
    assert seat["hold_expires_at"] == stamp(datetime.fromtimestamp(expire_by, timezone.utc))


@pytest.mark.parametrize("status, code", [("cancelled", 200), ("expired", 200), ("paid", 502)])
def test_unusable_existing_link(client, db_path, razorpay_api, status, code):
    hold(client)
    razorpay_api.replies["POST"].append(requests.exceptions.ReadTimeout())
    create_link(client)
    body = json.loads(razorpay_api.sent[-1][0].body)
    razorpay_api.create(body)["status"] = status
    assert create_link(client).status_code == code
    assert len(razorpay_api.links) == (2 if code == 200 else 1)
