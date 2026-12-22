"""Settings. Secrets come only from the environment / .env."""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# The one place the salon's name is set. Messages, the dashboard and payment links use it.
BUSINESS_NAME = "Aurelia Studio"


@dataclass(frozen=True)
class Settings:
    tool_key: str
    razorpay_key_id: str
    razorpay_key_secret: str
    razorpay_webhook_secret: str
    razorpay_mock: bool
    kipps_mock: bool
    kipps_base_url: str
    kipps_auth_header: str
    kipps_api_key: str
    kipps_org_id: str
    kipps_webhook_url: str
    kipps_webhook_key: str
    owner_phone: str
    dashboard_key: str
    discount_cap_percent: int
    tick_seconds: int
    precreate_links: bool
    db_path: str


def _int(name: str, default: int) -> int:
    return int(os.getenv(name) or default)


def get_settings() -> Settings:
    return Settings(
        tool_key=os.getenv("TOOL_KEY", ""),
        razorpay_key_id=os.getenv("RAZORPAY_KEY_ID", ""),
        razorpay_key_secret=os.getenv("RAZORPAY_KEY_SECRET", ""),
        razorpay_webhook_secret=os.getenv("RAZORPAY_WEBHOOK_SECRET", ""),
        razorpay_mock=os.getenv("RAZORPAY_MOCK", "1") == "1",
        kipps_mock=os.getenv("KIPPS_MOCK", "1") == "1",
        kipps_base_url=os.getenv("KIPPS_BASE_URL", ""),
        kipps_auth_header=os.getenv("KIPPS_AUTH_HEADER", ""),
        kipps_api_key=os.getenv("KIPPS_API_KEY", ""),
        kipps_org_id=os.getenv("KIPPS_ORG_ID", ""),
        kipps_webhook_url=os.getenv("KIPPS_WEBHOOK_URL", ""),
        kipps_webhook_key=os.getenv("KIPPS_WEBHOOK_KEY", ""),
        owner_phone=os.getenv("OWNER_PHONE", ""),
        dashboard_key=os.getenv("DASHBOARD_KEY", ""),
        discount_cap_percent=max(0, min(90, _int("DISCOUNT_CAP_PERCENT", 10))),
        tick_seconds=_int("TICK_SECONDS", 30),
        precreate_links=os.getenv("PRECREATE_LINKS", "1") == "1",
        db_path=os.getenv("DB_PATH") or str(ROOT / "seatlock.db"),
    )
