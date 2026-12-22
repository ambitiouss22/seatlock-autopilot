"""The one source of time. Routes receive it through get_now, so tests can fast-forward."""
from datetime import datetime, timedelta, timezone

FORMAT = "%Y-%m-%d %H:%M:%S"  # UTC, the same shape as SQLite's datetime('now')


def get_now() -> datetime:
    return datetime.now(timezone.utc)


def stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime(FORMAT)


def parse(text: str) -> datetime:
    return datetime.strptime(text, FORMAT).replace(tzinfo=timezone.utc)


def iso(text: str) -> str:
    return text.replace(" ", "T") + "Z"


class FakeClock:
    """A clock that moves only when told to, for tests and simulators."""

    def __init__(self, start: datetime | None = None):
        self.now = (start or get_now()).replace(microsecond=0)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now += timedelta(**kwargs)
