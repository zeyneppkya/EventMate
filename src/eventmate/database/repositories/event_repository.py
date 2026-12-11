"""Etkinlik sorguları (salt okunur)."""

import sqlite3

from eventmate.database.connection import now_str

# Kalan kontenjan her sorguda hesaplanır: capacity - sold_tickets
_EVENT_COLUMNS = """
    event_id, title, category, city, venue, event_date, price,
    capacity, sold_tickets, capacity - sold_tickets AS remaining, status
"""


def get_event_by_id(conn: sqlite3.Connection, event_id: int) -> dict | None:
    row = conn.execute(
        f"SELECT {_EVENT_COLUMNS} FROM events WHERE event_id = ?", (event_id,)
    ).fetchone()
    return dict(row) if row else None


def search_events(
    conn: sqlite3.Connection,
    category: str | None = None,
    city: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    max_price: float | None = None,
    only_available: bool = False,
    include_past: bool = False,
    limit: int = 20,
) -> list[dict]:
    """Aktif etkinlikleri filtreler. Tarihler 'YYYY-MM-DD' veya 'YYYY-MM-DD HH:MM' olabilir."""
    conditions = ["status = 'aktif'"]
    params: list = []

    if category:
        conditions.append("tr_lower(category) = tr_lower(?)")
        params.append(category)
    if city:
        conditions.append("tr_lower(city) = tr_lower(?)")
        params.append(city)
    if not include_past:
        conditions.append("event_date >= ?")
        params.append(now_str())
    if date_from:
        conditions.append("event_date >= ?")
        params.append(date_from)
    if date_to:
        # Yalnızca gün verilmişse o günün tamamı dahil olsun
        if len(date_to) == 10:
            date_to += " 23:59"
        conditions.append("event_date <= ?")
        params.append(date_to)
    if max_price is not None:
        conditions.append("price <= ?")
        params.append(max_price)
    if only_available:
        conditions.append("capacity - sold_tickets > 0")

    sql = (
        f"SELECT {_EVENT_COLUMNS} FROM events WHERE {' AND '.join(conditions)} "
        "ORDER BY event_date LIMIT ?"
    )
    params.append(limit)
    return [dict(row) for row in conn.execute(sql, params)]


def get_remaining_capacity(conn: sqlite3.Connection, event_id: int) -> dict | None:
    row = conn.execute(
        """SELECT event_id, title, status, capacity, sold_tickets,
                  capacity - sold_tickets AS remaining
           FROM events WHERE event_id = ?""",
        (event_id,),
    ).fetchone()
    return dict(row) if row else None


def find_similar_events(
    conn: sqlite3.Connection, event_id: int, days_window: int = 7, limit: int = 5
) -> list[dict] | None:
    """Aynı kategorideki veya ±days_window gün içindeki, yeri olan aktif etkinlikleri bulur.

    Sıralama: önce aynı kategori, sonra aynı şehir, sonra tarihe yakınlık.
    Referans etkinlik yoksa None döner.
    """
    ref = get_event_by_id(conn, event_id)
    if ref is None:
        return None

    rows = conn.execute(
        f"""SELECT {_EVENT_COLUMNS},
                   category = :category AS same_category,
                   city = :city AS same_city,
                   ROUND(ABS(julianday(event_date) - julianday(:ref_date)), 1) AS day_diff
            FROM events
            WHERE event_id != :event_id
              AND status = 'aktif'
              AND capacity - sold_tickets > 0
              AND event_date >= :now
              AND (category = :category
                   OR ABS(julianday(event_date) - julianday(:ref_date)) <= :window)
            ORDER BY same_category DESC, same_city DESC, day_diff ASC
            LIMIT :limit""",
        {
            "event_id": event_id,
            "category": ref["category"],
            "city": ref["city"],
            "ref_date": ref["event_date"],
            "now": now_str(),
            "window": days_window,
            "limit": limit,
        },
    ).fetchall()

    result = []
    for row in rows:
        item = dict(row)
        item["same_category"] = bool(item["same_category"])
        item["same_city"] = bool(item["same_city"])
        result.append(item)
    return result
