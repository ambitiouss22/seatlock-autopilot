import asyncio
import logging
import sqlite3
from contextlib import asynccontextmanager, suppress
from typing import Annotated

from fastapi import Depends, FastAPI

from brain import kipps_contacts
from brain.clock import get_now
from brain.config import get_settings
from brain.db import connect, get_db, init_db
from brain.lifecycle import tick
from brain.routes import admin, sales, tools, webhooks  # noqa: F401 (sales adds routes)


def tick_once() -> None:
    conn = connect()
    try:
        tick(conn, get_now())
    finally:
        conn.close()


async def tick_forever(seconds: int) -> None:
    while True:
        await asyncio.sleep(seconds)
        try:
            await asyncio.to_thread(tick_once)
        except Exception:  # one bad tick must not stop the timers
            logging.getLogger("seatlock").exception("lifecycle tick failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if kipps_contacts.offline_requested():
        # A hard switch for demos: no .env value or setting can turn the Kipps sync back on.
        kipps_contacts.disable()
        logging.getLogger("seatlock").warning(
            "SEATLOCK_OFFLINE is on: the Kipps Contacts sync is disabled")
    conn = connect()
    try:
        init_db(conn)
    finally:
        conn.close()
    seconds = get_settings().tick_seconds
    task = asyncio.create_task(tick_forever(seconds)) if seconds > 0 else None
    yield
    if tools.PRECREATING:  # let links being prepared finish
        await asyncio.wait(set(tools.PRECREATING), timeout=5)
    if task:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="seatlock", lifespan=lifespan)
app.include_router(tools.router)
app.include_router(webhooks.router)
app.include_router(admin.router)


@app.get("/health")
def health(db: Annotated[sqlite3.Connection, Depends(get_db)]) -> dict[str, str]:
    db.execute("SELECT 1")
    return {"status": "ok"}
