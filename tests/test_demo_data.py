from datetime import timedelta

import pytest

from brain.clock import get_now, stamp
from scripts import load_demo_data
from tests.test_tools import query


@pytest.mark.parametrize("name", ["seatlock.db", "SeatLock.DB"])
def test_refuses_the_real_database(tmp_path, name):
    path = tmp_path / name
    path.write_bytes(b"keep me")
    with pytest.raises(SystemExit, match="Refusing"):
        load_demo_data.load(path, force=True)
    assert path.read_bytes() == b"keep me"


def test_loads_two_days_of_data(tmp_path):
    path = tmp_path / "demo.db"
    load_demo_data.load(path)
    now = get_now()

    with pytest.raises(SystemExit, match="already exists"):
        load_demo_data.load(path)

    db = str(path)
    live = len(load_demo_data.LIVE_HOLDS)
    assert query(db, "SELECT COUNT(*) FROM leads")[0][0] == 30 + live
    assert query(db, "SELECT COUNT(*) FROM seats WHERE status = 'held'")[0][0] == live

    for table in ("leads", "events", "payments", "outbox"):
        first, last = query(db, f"SELECT MIN(created_at), MAX(created_at) FROM {table}")[0]
        assert stamp(now - timedelta(hours=48, minutes=5)) <= first, table
        assert last <= stamp(now), table
    first, last = query(db, "SELECT MIN(created_at), MAX(created_at) FROM payments")[0]
    assert first < stamp(now - timedelta(hours=36))
    [race] = query(db, "SELECT name FROM slot_names WHERE slot = 'slot-race'")
    assert race["name"] == "Last-chair race (1 chair)"

    load_demo_data.load(path, force=True)
    assert query(db, "SELECT COUNT(*) FROM leads")[0][0] == 30 + live
