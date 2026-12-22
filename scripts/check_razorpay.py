"""Make one small authenticated Razorpay call and report how it went. Never prints keys."""
import contextlib
import io
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brain.config import get_settings
from brain.razorpay_svc import TIMEOUT, error_details, make_client


def main() -> int:
    settings = get_settings()
    if not (settings.razorpay_key_id and settings.razorpay_key_secret):
        print("No HTTP call: RAZORPAY_KEY_ID or RAZORPAY_KEY_SECRET is not set")
        return 1
    try:
        client, responses = make_client(settings)
    except RuntimeError as exc:  # not a test key
        print(f"No HTTP call: {exc}")
        return 1

    start = time.monotonic()
    try:
        with contextlib.redirect_stdout(io.StringIO()):  # the SDK prints its own messages
            client.payment_link.all({"count": 1}, timeout=TIMEOUT)
    except Exception as exc:
        details = error_details(exc, responses)
        status = details.pop("http_status", "none")
        print(f"HTTP status: {status}")
        print(f"Time: {time.monotonic() - start:.2f}s")
        print("Failed: " + " - ".join(str(value) for value in details.values()))
        return 1
    print(f"HTTP status: {responses[-1].status_code}")
    print(f"Time: {time.monotonic() - start:.2f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
