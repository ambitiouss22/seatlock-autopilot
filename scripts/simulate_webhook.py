"""Send a signed payment_link.paid webhook to the local server."""
import argparse
import hashlib
import hmac
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

from brain.config import get_settings
from brain.db import connect


def build_payload(payment) -> bytes:
    return json.dumps(
        {
            "entity": "event",
            "event": "payment_link.paid",
            "contains": ["payment_link", "payment"],
            "payload": {
                "payment_link": {
                    "entity": {
                        "id": payment["payment_link_id"],
                        "reference_id": payment["reference_id"],
                        "amount": payment["amount_paise"],
                        "amount_paid": payment["amount_paise"],
                        "currency": "INR",
                        "status": "paid",
                    }
                },
                "payment": {"entity": {"id": f"pay_sim_{payment['id']}", "status": "captured"}},
            },
        }
    ).encode()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-id", help="default: the latest payment still 'created'")
    parser.add_argument("--event-id", help="reuse an id to test a replay")
    parser.add_argument("--url", default="http://127.0.0.1:8000/webhooks/razorpay")
    args = parser.parse_args()

    settings = get_settings()
    if not settings.razorpay_webhook_secret:
        sys.exit("RAZORPAY_WEBHOOK_SECRET is empty; set it in .env")

    conn = connect()
    try:
        latest = "SELECT * FROM payments WHERE {} ORDER BY id DESC LIMIT 1"
        if args.reference_id:
            payment = conn.execute(latest.format("reference_id = ?"), (args.reference_id,)).fetchone()
        else:
            # A replay targets the payment that recorded this id; a new id, the latest unpaid one.
            payment = conn.execute(
                latest.format("razorpay_event_id = ?"), (args.event_id,)
            ).fetchone() or conn.execute(latest.format("status = 'created'")).fetchone()
    finally:
        conn.close()
    if payment is None:
        sys.exit("No matching payment; create a payment link first")

    body = build_payload(payment)
    event_id = args.event_id or f"evt_sim_{uuid.uuid4().hex}"
    signature = hmac.new(
        settings.razorpay_webhook_secret.encode(), body, hashlib.sha256
    ).hexdigest()
    response = httpx.post(
        args.url,
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Razorpay-Signature": signature,
            "X-Razorpay-Event-Id": event_id,
        },
    )
    print(f"reference_id={payment['reference_id']} event_id={event_id}")
    print(response.status_code, response.text)


if __name__ == "__main__":
    main()
