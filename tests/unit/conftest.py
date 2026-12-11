"""Testler için geçici veritabanı. Gerçek data/eventmate.db dosyasına dokunulmaz."""

import pytest

from eventmate.database.connection import get_connection
from eventmate.database.seed import create_schema

USERS = [
    (1, "Test Bir", "bir@example.com"),
    (2, "Test İki", "iki@example.com"),
    (3, "Test Üç", "uc@example.com"),
]

# (event_id, title, category, city, venue, event_date, price, capacity, sold_tickets, status)
EVENTS = [
    (1, "Açık Atölye", "Atölyeler", "İstanbul", "A", "2027-03-01 10:00", 100, 10, 5, "aktif"),
    (2, "Dolu Atölye", "Atölyeler", "İstanbul", "A", "2027-03-03 10:00", 150, 2, 2, "aktif"),
    (3, "Son Koltuk Konseri", "Konser ve müzik etkinlikleri", "Ankara", "B", "2027-03-02 20:00", 300, 1, 0, "aktif"),
    (4, "İptal Atölye", "Atölyeler", "İzmir", "C", "2027-03-05 10:00", 100, 10, 0, "iptal"),
    (5, "Geçmiş Maç", "Spor etkinlikleri", "Ankara", "D", "2020-01-01 10:00", 50, 10, 0, "aktif"),
    (6, "Uzak Maç", "Spor etkinlikleri", "İzmir", "E", "2027-09-01 18:00", 80, 10, 1, "aktif"),
    (7, "Yakın Tarihli Maç", "Spor etkinlikleri", "Ankara", "F", "2027-03-04 18:00", 80, 10, 3, "aktif"),
]


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.db"
    conn = get_connection(path)
    create_schema(conn)
    conn.executemany("INSERT INTO users VALUES (?, ?, ?)", USERS)
    conn.executemany(
        """INSERT INTO events (event_id, title, category, city, venue, event_date,
                               price, capacity, sold_tickets, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        EVENTS,
    )
    conn.close()
    return path


@pytest.fixture
def conn(db_path):
    c = get_connection(db_path)
    yield c
    c.close()
