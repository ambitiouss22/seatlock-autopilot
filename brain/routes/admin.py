"""Owner-side endpoints, protected by DASHBOARD_KEY."""
import base64
import binascii
import hmac
import html
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import HTMLResponse

from brain.clock import get_now
from brain.config import BUSINESS_NAME, get_settings
from brain.db import get_db
from brain.lifecycle import tick
from brain.routes.tools import LoggedRoute
from brain.stats import collect

DASHBOARD = Path(__file__).resolve().parent.parent / "dashboard.html"


def require_dashboard(
    x_dashboard_key: Annotated[str, Header()] = "",
    authorization: Annotated[str, Header()] = "",
) -> None:
    """Accept X-Dashboard-Key, or HTTP Basic with the key as the password."""
    supplied = x_dashboard_key
    scheme, _, encoded = authorization.partition(" ")
    if not supplied and scheme.lower() == "basic":
        try:
            supplied = base64.b64decode(encoded).decode().partition(":")[2]
        except (binascii.Error, UnicodeDecodeError):
            supplied = ""
    expected = get_settings().dashboard_key
    # An unset DASHBOARD_KEY rejects everything.
    if not expected or not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Dashboard key required",
                            headers={"WWW-Authenticate": 'Basic realm="seatlock"'})


router = APIRouter(route_class=LoggedRoute, dependencies=[Depends(require_dashboard)])
Db = Annotated[sqlite3.Connection, Depends(get_db)]
Now = Annotated[datetime, Depends(get_now)]


@router.post("/admin/tick", name="admin_tick")
def admin_tick(db: Db, now: Now) -> dict:
    return tick(db, now)


@router.get("/api/stats", name="stats")
def stats(db: Db, now: Now) -> dict:
    return collect(db, now)


@router.get("/dashboard", name="dashboard", response_class=HTMLResponse)
def dashboard() -> str:
    page = DASHBOARD.read_text(encoding="utf-8")
    return page.replace("{{BUSINESS_NAME}}", html.escape(BUSINESS_NAME))
