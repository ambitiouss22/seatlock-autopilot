from brain.db import connect
from db.seed import seed


def test_seed_creates_18_chairs_and_is_rerunnable(tmp_path):
    conn = connect(tmp_path / "test.db")
    try:
        seed(conn)
        seed(conn)
        per_slot = conn.execute("SELECT COUNT(*) FROM seats GROUP BY slot").fetchall()
        assert [row[0] for row in per_slot] == [6, 6, 6]
        assert conn.execute("SELECT COUNT(*) FROM price_tiers").fetchone()[0] == 2
    finally:
        conn.close()
