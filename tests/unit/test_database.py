"""Bağlantı, şema kısıtları ve seed verisi testleri."""

import sqlite3
from collections import Counter
from datetime import datetime, timedelta

import pytest

from eventmate.database.connection import get_connection
from eventmate.database.seed import WAITLIST_EVENT_ID, load_events, seed

CATEGORIES = {
    "Konser ve müzik etkinlikleri",
    "Tiyatro ve sahne sanatları",
    "Spor etkinlikleri",
    "Eğitim ve seminerler",
    "Teknoloji ve yazılım etkinlikleri",
    "Atölyeler",
    "Festival ve fuarlar",
    "Üniversite ve kulüp etkinlikleri",
}


# --- Bağlantı ---

def test_connection_enables_foreign_keys_and_row_factory(conn):
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    row = conn.execute("SELECT title FROM events WHERE event_id = 1").fetchone()
    assert row["title"] == "Açık Atölye"


# --- Şema kısıtları ---

@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO events (title, category, event_date, price, capacity) VALUES (NULL, 'Atölyeler', '2027-01-01 10:00', 0, 1)",
        "INSERT INTO events (title, category, event_date, price, capacity) VALUES ('x', 'Konser', '2027-01-01 10:00', 0, 1)",
        "INSERT INTO events (title, category, event_date, price, capacity, sold_tickets) VALUES ('x', 'Atölyeler', '2027-01-01 10:00', 0, 1, 2)",
        "INSERT INTO events (title, category, event_date, price, capacity, status) VALUES ('x', 'Atölyeler', '2027-01-01 10:00', 0, 1, 'bitti')",
        "INSERT INTO users (name, email) VALUES ('Kopya', 'bir@example.com')",
        "INSERT INTO tickets (event_id, user_id, ticket_code) VALUES (999, 1, 'X')",
        "INSERT INTO tickets (event_id, user_id) VALUES (NULL, 1)",
    ],
)
def test_schema_rejects_invalid_rows(conn, sql):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(sql)


def test_schema_unique_event_user_pairs(conn):
    conn.execute("INSERT INTO tickets (event_id, user_id, ticket_code) VALUES (1, 1, 'A')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO tickets (event_id, user_id, ticket_code) VALUES (1, 1, 'B')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO tickets (event_id, user_id, ticket_code) VALUES (1, 2, 'A')")
    conn.execute("INSERT INTO waiting_list (event_id, user_id, position) VALUES (2, 1, 1)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO waiting_list (event_id, user_id, position) VALUES (2, 1, 2)")


def test_schema_defaults(conn):
    conn.execute(
        "INSERT INTO events (event_id, title, category, event_date, price, capacity) "
        "VALUES (50, 'x', 'Atölyeler', '2027-01-01 10:00', 0, 5)"
    )
    event = conn.execute("SELECT sold_tickets, status FROM events WHERE event_id = 50").fetchone()
    assert (event["sold_tickets"], event["status"]) == (0, "aktif")
    conn.execute("INSERT INTO tickets (event_id, user_id, ticket_code) VALUES (50, 1, 'D')")
    assert conn.execute("SELECT created_at FROM tickets").fetchone()[0] is not None


def test_created_at_uses_local_time(conn):
    conn.execute("INSERT INTO waiting_list (event_id, user_id, position) VALUES (2, 1, 1)")
    created = conn.execute("SELECT created_at FROM waiting_list").fetchone()[0]
    diff = abs(datetime.strptime(created, "%Y-%m-%d %H:%M:%S") - datetime.now())
    assert diff < timedelta(minutes=1)


# --- Seed verisi ---

def test_seed_json_content():
    events = load_events()
    assert len(events) == 60
    counts = Counter(e["category"] for e in events)
    assert set(counts) == CATEGORIES
    assert all(e["event_date"].startswith("2027-") for e in events)
    assert sum(e["sold_tickets"] == e["capacity"] for e in events) >= 5  # dolu
    assert sum(0 < e["capacity"] - e["sold_tickets"] <= 5 for e in events) >= 5  # neredeyse dolu
    assert sum(e["status"] == "iptal" for e in events) >= 2


def test_seed_json_has_similar_events():
    """Aynı kategori + aynı şehirde birden fazla etkinlik olan gruplar var mı?"""
    groups = Counter((e["category"], e["city"]) for e in load_events() if e["status"] == "aktif")
    assert sum(n >= 2 for n in groups.values()) >= 5


def test_seed_creates_database(tmp_path):
    path = seed(tmp_path / "seeded.db")
    conn = get_connection(path)
    count = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    assert count("SELECT COUNT(*) FROM users") == 5
    assert count("SELECT COUNT(*) FROM events") == 60
    waiting = conn.execute(
        "SELECT position FROM waiting_list WHERE event_id = ? ORDER BY position", (WAITLIST_EVENT_ID,)
    ).fetchall()
    assert [w[0] for w in waiting] == [1, 2]
    event = conn.execute(
        "SELECT capacity, sold_tickets FROM events WHERE event_id = ?", (WAITLIST_EVENT_ID,)
    ).fetchone()
    assert event["capacity"] == event["sold_tickets"]  # bekleme listesi dolu etkinlikte
    conn.close()


def test_seed_is_repeatable(tmp_path):
    path = tmp_path / "seeded.db"
    seed(path)
    seed(path)  # ikinci çalıştırma dosyayı silip yeniden oluşturur
    conn = get_connection(path)
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 60
    conn.close()
