"""Bekleme listesi işlemleri."""

import sqlite3

from eventmate.database.connection import error_result, now_str, run_in_transaction
from eventmate.database.repositories.ticket_repository import has_ticket


def get_position(conn: sqlite3.Connection, event_id: int, user_id: int) -> int | None:
    row = conn.execute(
        "SELECT position FROM waiting_list WHERE event_id = ? AND user_id = ?",
        (event_id, user_id),
    ).fetchone()
    return row["position"] if row else None


def get_waiting_list(conn: sqlite3.Connection, event_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT w.waiting_id, w.position, w.created_at, u.user_id, u.name
           FROM waiting_list w JOIN users u ON u.user_id = w.user_id
           WHERE w.event_id = ?
           ORDER BY w.position""",
        (event_id,),
    )
    return [dict(row) for row in rows]


def _add_to_waiting_list(conn: sqlite3.Connection, event_id: int, user_id: int) -> dict:
    if not conn.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone():
        return error_result("USER_NOT_FOUND", f"Kullanıcı bulunamadı (user_id={user_id}).")

    event = conn.execute(
        """SELECT event_id, title, event_date, status, capacity - sold_tickets AS remaining
           FROM events WHERE event_id = ?""",
        (event_id,),
    ).fetchone()
    if event is None:
        return error_result("EVENT_NOT_FOUND", f"Etkinlik bulunamadı (event_id={event_id}).")
    if event["status"] != "aktif":
        return error_result(
            "EVENT_NOT_ACTIVE", f"'{event['title']}' etkinliği aktif değil (durum: {event['status']})."
        )
    if event["event_date"] < now_str():
        return error_result(
            "EVENT_IN_PAST", f"'{event['title']}' etkinliğinin tarihi geçmiş ({event['event_date']})."
        )
    if has_ticket(conn, event_id, user_id):
        return error_result(
            "ALREADY_HAS_TICKET", f"Kullanıcının '{event['title']}' etkinliği için zaten bileti var."
        )

    existing = get_position(conn, event_id, user_id)
    if existing is not None:
        result = error_result(
            "ALREADY_IN_WAITING_LIST",
            f"Kullanıcı '{event['title']}' bekleme listesinde zaten {existing}. sırada.",
        )
        result["position"] = existing
        return result

    if event["remaining"] > 0:
        return error_result(
            "SEATS_AVAILABLE",
            f"'{event['title']}' etkinliğinde hâlâ {event['remaining']} yer var; "
            "bekleme listesi yerine bilet alınabilir.",
        )

    position = conn.execute(
        "SELECT COALESCE(MAX(position), 0) + 1 FROM waiting_list WHERE event_id = ?",
        (event_id,),
    ).fetchone()[0]
    cursor = conn.execute(
        "INSERT INTO waiting_list (event_id, user_id, position) VALUES (?, ?, ?)",
        (event_id, user_id, position),
    )
    return {
        "success": True,
        "waiting_id": cursor.lastrowid,
        "event_id": event_id,
        "event_title": event["title"],
        "user_id": user_id,
        "position": position,
    }


def add_to_waiting_list(conn: sqlite3.Connection, event_id: int, user_id: int) -> dict:
    """Dolu etkinlikte kullanıcıyı sıranın sonuna ekler ve sırasını döndürür."""
    return run_in_transaction(conn, _add_to_waiting_list, event_id, user_id)
