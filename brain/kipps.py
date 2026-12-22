"""Kipps client. API auth is unresolved, so it is all configuration; only mock mode is proven."""
import httpx

from brain.config import Settings, get_settings

# TODO: set to the send-message path from Kipps' API docs. Empty on purpose: do not guess it.
SEND_PATH = ""


def auth_headers(settings: Settings) -> dict[str, str]:
    # TODO: confirm the header name and value format with Kipps (KIPPS_AUTH_HEADER).
    # TODO: confirm where KIPPS_ORG_ID goes (header, path or body).
    return {settings.kipps_auth_header: settings.kipps_api_key}


def send_message(phone: str, text: str) -> dict:
    settings = get_settings()
    if settings.kipps_mock:
        return {"mock": True, "phone": phone, "text": text}
    if not (SEND_PATH and settings.kipps_base_url and settings.kipps_auth_header
            and settings.kipps_api_key):
        raise NotImplementedError("Kipps API is not configured; set KIPPS_MOCK=1")
    # TODO: confirm the request body with Kipps; these field names are placeholders.
    response = httpx.post(
        settings.kipps_base_url.rstrip("/") + SEND_PATH,
        headers=auth_headers(settings),
        json={"to": phone, "text": text},
        timeout=10,
    )
    response.raise_for_status()
    return response.json()
