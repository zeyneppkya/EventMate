"""Veritabanını sıfırdan oluşturur ve demo verisiyle doldurur.

Çalıştırma (önce bir kez: python -m pip install -e .):
    python -m eventmate.database.seed
"""

import json
from pathlib import Path

from eventmate.database.connection import (
    PROJECT_ROOT,
    SCHEMA_PATH,
    get_connection,
    get_db_path,
)

SEED_EVENTS_PATH = PROJECT_ROOT / "data" / "seed_events.json"

DEMO_USERS = [
    {"user_id": 1, "name": "Ayşe Yılmaz", "email": "ayse.yilmaz@example.com"},
    {"user_id": 2, "name": "Mehmet Demir", "email": "mehmet.demir@example.com"},
    {"user_id": 3, "name": "Elif Kaya", "email": "elif.kaya@example.com"},
    {"user_id": 4, "name": "Can Öztürk", "email": "can.ozturk@example.com"},
    {"user_id": 5, "name": "Deniz Arslan", "email": "deniz.arslan@example.com"},
]

# Dolu bir etkinlik (event_id=1, "Caz Gecesi: Akustik Trio") için hazır bekleme listesi.
WAITLIST_EVENT_ID = 1
WAITLIST_USER_IDS = [2, 3]  # sıra 1: Mehmet, sıra 2: Elif


def create_schema(conn) -> None:
    """schema.sql dosyasını çalıştırır."""
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))


def load_events(path: Path = SEED_EVENTS_PATH) -> list[dict]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def seed(db_path=None) -> Path:
    """Veritabanı dosyasını silip yeniden oluşturur. Oluşturulan dosyanın yolunu döndürür."""
    path = Path(db_path) if db_path is not None else get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()

    conn = get_connection(path)
    try:
        create_schema(conn)
        conn.execute("BEGIN")
        try:
            conn.executemany(
                "INSERT INTO users (user_id, name, email) VALUES (:user_id, :name, :email)",
                DEMO_USERS,
            )
            conn.executemany(
                """INSERT INTO events (event_id, title, category, city, venue, event_date,
                                       price, capacity, sold_tickets, status)
                   VALUES (:event_id, :title, :category, :city, :venue, :event_date,
                           :price, :capacity, :sold_tickets, :status)""",
                load_events(),
            )
            for position, user_id in enumerate(WAITLIST_USER_IDS, start=1):
                conn.execute(
                    "INSERT INTO waiting_list (event_id, user_id, position) VALUES (?, ?, ?)",
                    (WAITLIST_EVENT_ID, user_id, position),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    return path


def main() -> None:
    path = seed()
    conn = get_connection(path)
    try:
        count = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
        print(f"Veritabanı oluşturuldu: {path}")
        print(f"  Kullanıcı          : {count('SELECT COUNT(*) FROM users')}")
        print(f"  Etkinlik           : {count('SELECT COUNT(*) FROM events')}")
        print(f"  Kategori           : {count('SELECT COUNT(DISTINCT category) FROM events')}")
        print(f"  Dolu etkinlik      : {count('SELECT COUNT(*) FROM events WHERE sold_tickets = capacity')}")
        cancelled_sql = "SELECT COUNT(*) FROM events WHERE status = 'iptal'"
        print(f"  İptal etkinlik     : {count(cancelled_sql)}")
        print(f"  Bekleme listesi    : {count('SELECT COUNT(*) FROM waiting_list')}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
