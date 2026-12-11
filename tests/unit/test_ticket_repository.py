import threading

from eventmate.database.connection import get_connection
from eventmate.database.repositories import ticket_repository as repo


def test_buy_ticket_success_updates_sold_tickets(conn):
    result = repo.buy_ticket(conn, 1, 1)
    assert result["success"] is True
    assert result["ticket_code"].startswith("EVM-")
    assert result["remaining"] == 4
    sold = conn.execute("SELECT sold_tickets FROM events WHERE event_id = 1").fetchone()[0]
    assert sold == 6
    assert repo.has_ticket(conn, 1, 1)


def test_buy_last_seat_then_sold_out(conn):
    assert repo.buy_ticket(conn, 3, 1)["success"] is True
    result = repo.buy_ticket(conn, 3, 2)
    assert result["success"] is False
    assert result["error"] == "SOLD_OUT"


def test_buy_full_event_returns_sold_out(conn):
    assert repo.buy_ticket(conn, 2, 1)["error"] == "SOLD_OUT"


def test_second_ticket_same_event_rejected(conn):
    repo.buy_ticket(conn, 1, 1)
    result = repo.buy_ticket(conn, 1, 1)
    assert result["error"] == "ALREADY_HAS_TICKET"
    sold = conn.execute("SELECT sold_tickets FROM events WHERE event_id = 1").fetchone()[0]
    assert sold == 6  # ikinci deneme satışı artırmadı


def test_buy_errors_have_readable_messages(conn):
    cases = {
        (999, 1): "EVENT_NOT_FOUND",
        (1, 999): "USER_NOT_FOUND",
        (4, 1): "EVENT_NOT_ACTIVE",
        (5, 1): "EVENT_IN_PAST",
    }
    for (event_id, user_id), code in cases.items():
        result = repo.buy_ticket(conn, event_id, user_id)
        assert result["success"] is False
        assert result["error"] == code
        assert result["message"]


def test_failed_purchase_leaves_no_open_transaction(conn):
    repo.buy_ticket(conn, 2, 1)  # dolu -> ROLLBACK
    assert conn.in_transaction is False


def test_buying_removes_user_from_waiting_list_and_shifts_queue(conn):
    for user_id in (1, 2, 3):  # dolu etkinlik 2'nin listesi: 1, 2, 3
        conn.execute(
            "INSERT INTO waiting_list (event_id, user_id, position) VALUES (2, ?, ?)",
            (user_id, user_id),
        )
    conn.execute("UPDATE events SET sold_tickets = 1 WHERE event_id = 2")  # bir yer açıldı

    result = repo.buy_ticket(conn, 2, 2)
    assert result["success"] is True
    assert result["removed_from_waiting_list"] is True
    queue = conn.execute(
        "SELECT user_id, position FROM waiting_list WHERE event_id = 2 ORDER BY position"
    ).fetchall()
    assert [tuple(r) for r in queue] == [(1, 1), (3, 2)]


def test_buying_without_waiting_list_entry(conn):
    assert repo.buy_ticket(conn, 1, 1)["removed_from_waiting_list"] is False


def test_get_tickets_by_user(conn):
    repo.buy_ticket(conn, 1, 2)
    repo.buy_ticket(conn, 3, 2)
    tickets = repo.get_tickets_by_user(conn, 2)
    assert [t["event_id"] for t in tickets] == [1, 3]  # tarihe göre sıralı
    assert repo.get_tickets_by_user(conn, 3) == []


def test_concurrent_purchases_never_exceed_capacity(db_path):
    """Kapasite 3 olan etkinliğe aynı anda 8 kullanıcı bilet almaya çalışır."""
    setup = get_connection(db_path)
    setup.execute(
        "INSERT INTO events (event_id, title, category, event_date, price, capacity) "
        "VALUES (100, 'Yarış Testi', 'Atölyeler', '2027-05-01 10:00', 0, 3)"
    )
    setup.executemany(
        "INSERT INTO users (user_id, name, email) VALUES (?, ?, ?)",
        [(u, f"U{u}", f"u{u}@example.com") for u in range(10, 18)],
    )
    setup.close()

    barrier = threading.Barrier(8)
    results = []

    def worker(user_id):
        c = get_connection(db_path)
        barrier.wait()
        results.append(repo.buy_ticket(c, 100, user_id))
        c.close()

    threads = [threading.Thread(target=worker, args=(u,)) for u in range(10, 18)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(r["success"] for r in results) == 3
    assert all(r["error"] == "SOLD_OUT" for r in results if not r["success"])
    check = get_connection(db_path)
    assert check.execute("SELECT sold_tickets FROM events WHERE event_id = 100").fetchone()[0] == 3
    assert check.execute("SELECT COUNT(*) FROM tickets WHERE event_id = 100").fetchone()[0] == 3
    check.close()
