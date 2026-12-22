"""Razorpay payment links (test mode only)."""
import logging
from datetime import datetime, timezone

from brain.config import BUSINESS_NAME, get_settings
from brain.phone import mask

# (connect, read). The connect limit applies to each address, so a dead one is left quickly.
TIMEOUT = (5, 40)
# A link found by reference_id is reused only with at least this long left: the new expiry is
# 16 minutes ahead, so this allows one up to 14 minutes older.
OLDEST_REUSE_SECONDS = 14 * 60
log = logging.getLogger("uvicorn.error")  # so failures show in the uvicorn log


class PaymentLinkError(Exception):
    """Creating a link failed. details is safe to log and store."""

    def __init__(self, details: dict):
        super().__init__(details["error"])
        self.details = details


def make_client(settings):
    """A Razorpay client, and a list that collects its HTTP responses.

    The SDK's exceptions carry no status code, so it has to be read from the response.
    """
    if not settings.razorpay_key_id.startswith("rzp_test_"):
        raise RuntimeError("Only Razorpay test keys (rzp_test_...) are allowed")

    import razorpay
    import requests

    responses: list = []
    session = requests.Session()
    session.hooks["response"].append(lambda response, **_: responses.append(response))
    auth = (settings.razorpay_key_id, settings.razorpay_key_secret)
    return razorpay.Client(session=session, auth=auth), responses


def error_details(exc: Exception, responses: list) -> dict:
    """The exception class and, for an HTTP error, the status and Razorpay's own explanation.

    Nothing from the request is included, so no keys or Authorization header.
    """
    import requests

    details: dict = {"error": type(exc).__name__}
    # A timeout or connection error got no response; any earlier one is not about it.
    if isinstance(exc, requests.exceptions.ConnectionError | requests.exceptions.Timeout):
        return details
    if not responses or responses[-1].ok:
        return details
    details["http_status"] = responses[-1].status_code
    try:
        error = responses[-1].json()["error"]
        for name in ("code", "description"):
            if error.get(name):
                details[name] = mask(str(error[name]))
    except (ValueError, KeyError, TypeError, AttributeError):
        pass  # not Razorpay's JSON, such as a proxy's error page
    return details


def _find_link(client, reference_id: str) -> dict | None:
    found = client.payment_link.all({"reference_id": reference_id}, timeout=TIMEOUT)
    links = found.get("payment_links", [])
    return next((link for link in links if link.get("reference_id") == reference_id), None)


def _find_or_create(client, body: dict) -> dict:
    """Return the link with this reference_id, creating it if there is none."""
    from razorpay.errors import BadRequestError

    base = body["reference_id"]
    # The second id is for when the first belongs to a link that can no longer be used.
    for reference_id in (base, f"{base}-{body['expire_by']}"):
        link = _find_link(client, reference_id)
        if link is None:
            try:
                return client.payment_link.create(
                    {**body, "reference_id": reference_id}, timeout=TIMEOUT)
            except BadRequestError as exc:  # someone else created it just now
                if "reference_id" not in str(exc) or not (link := _find_link(client, reference_id)):
                    raise
        if link.get("status") in ("paid", "partially_paid"):
            raise RuntimeError(f"Link {link['id']} for this hold is already paid; check it by hand")
        if (link.get("status") == "created" and link.get("amount") == body["amount"]
                and link.get("expire_by", 0) >= body["expire_by"] - OLDEST_REUSE_SECONDS):
            return link
    raise RuntimeError("No usable payment link for this hold")


def _request_link(client, body: dict) -> dict:
    """Try once more after a connection error.

    A read timeout is not retried: Razorpay has the request and may still be creating the link.
    The next call finds it by reference_id.
    """
    import requests

    try:
        return _find_or_create(client, body)
    except requests.exceptions.ConnectionError as exc:  # includes ConnectTimeout
        log.warning("Razorpay connection failed (%s); retrying once", type(exc).__name__)
    return _find_or_create(client, body)  # looks first, in case the request got through


def create_payment_link(lead: dict, seat: dict, amount_paise: int) -> dict:
    """Create a link that expires with the hold, or find the one already made for it.

    Returns id, short_url, reference_id and, from Razorpay, expire_by.
    lead needs id, phone and name; seat needs id, hold_ref and hold_expires_at (UTC, as stored).
    """
    settings = get_settings()
    expires = datetime.fromisoformat(seat["hold_expires_at"]).replace(tzinfo=timezone.utc)
    expire_by = int(expires.timestamp())
    # Stable for a hold and price, so asking again finds the same link. Razorpay allows 40 chars.
    reference_id = f"{seat['hold_ref'][:16]}-{amount_paise}"

    if settings.razorpay_mock or not (settings.razorpay_key_id and settings.razorpay_key_secret):
        return {
            "id": f"plink_mock_{reference_id}",
            "short_url": f"https://payments.invalid/{reference_id}",
            "reference_id": reference_id,
        }

    client, responses = make_client(settings)
    customer = {"contact": f"+{lead['phone']}"}
    if lead["name"]:
        customer["name"] = lead["name"]
    # A Standard payment link. Don't set upi_link: test mode does not support UPI links.
    body = {
        "amount": amount_paise,
        "currency": "INR",
        "accept_partial": False,
        "description": f"Adjustable booking advance - {BUSINESS_NAME}",
        "customer": customer,
        "expire_by": expire_by,
        "reference_id": reference_id,
        "notes": {"lead_id": str(lead["id"]), "seat_id": str(seat["id"])},
    }
    try:
        link = _request_link(client, body)
    except Exception as exc:
        details = error_details(exc, responses)
        log.error("Razorpay payment link failed: %s", details)
        raise PaymentLinkError(details) from exc
    return {"id": link["id"], "short_url": link["short_url"],
            "reference_id": link.get("reference_id", reference_id),
            "expire_by": link.get("expire_by", expire_by)}


def cancel_payment_link(link_id: str) -> None:
    """Cancel an unpaid link that has been replaced. Nothing to do for fake links."""
    settings = get_settings()
    if (settings.razorpay_mock or not (settings.razorpay_key_id and settings.razorpay_key_secret)
            or link_id.startswith("plink_mock_")):
        return

    import razorpay

    client = razorpay.Client(auth=(settings.razorpay_key_id, settings.razorpay_key_secret))
    client.payment_link.cancel(link_id, timeout=TIMEOUT)
