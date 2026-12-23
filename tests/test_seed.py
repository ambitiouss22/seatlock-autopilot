from brain.db import connect
from brain.db import init_db
from db.seed import WEEKEND_SLOTS, add_window, seed


def test_seed_creates_138_chairs_and_is_rerunnable(tmp_path):
    conn = connect(tmp_path / "test.db")
    try:
        seed(conn)
        seed(conn)
        per_slot = conn.execute("SELECT COUNT(*) FROM seats GROUP BY slot").fetchall()
        assert [row[0] for row in per_slot] == [6] * 23
        assert conn.execute("SELECT COUNT(*) FROM price_tiers").fetchone()[0] == 2
    finally:
        conn.close()


def test_reseed_adds_missing_windows_and_keeps_bookings(tmp_path):
    conn = connect(tmp_path / "test.db")
    try:
        init_db(conn)
        for slot, (name, tier) in WEEKEND_SLOTS.items():
            add_window(conn, slot, name, tier)
        conn.execute("INSERT INTO leads (id, phone) VALUES (1, '919876543210')")
        conn.execute("UPDATE seats SET status = 'sold', lead_id = 1 WHERE slot = 'slot-1' AND seat_no = 1")
        conn.execute("UPDATE seats SET status = 'held', lead_id = 1, hold_ref = 'ref', "
                     "hold_expires_at = '2099-01-01 00:00:00' WHERE slot = 'slot-2' AND seat_no = 1")
        conn.execute("INSERT INTO payments (lead_id, seat_id, amount_paise) "
                     "SELECT 1, id, 49900 FROM seats WHERE status = 'sold'")
        before = [tuple(r) for r in conn.execute("SELECT * FROM seats ORDER BY id")]
        paid = [tuple(r) for r in conn.execute("SELECT * FROM payments")]
        seed(conn)
        after = [tuple(r) for r in conn.execute("SELECT * FROM seats ORDER BY id")]
        assert after[:len(before)] == before
        assert len(after) == 138
        assert [tuple(r) for r in conn.execute("SELECT * FROM payments")] == paid
    finally:
        conn.close()
