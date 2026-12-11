"""Bilet işlemleri.

Yazma işlemleri exception fırlatmaz; {"success": False, "error": KOD, "message": ...}
biçiminde anlaşılır bir sonuç döndürür.
"""

import secrets
import sqlite3

from eventmate.database.connection import error_result, now_str, run_in_transaction


def has_ticket(conn: sqlite3.Connection, event_id: int, user_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM tickets WHERE event_id = ? AND user_id = ?", (event_id, user_id)
    ).fetchone()
    return row is not None


def get_tickets_by_user(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT t.ticket_id, t.ticket_code, t.created_at,
                  e.event_id, e.title, e.city, e.venue, e.event_date
           FROM tickets t JOIN events e ON e.event_id = t.event_id
           WHERE t.user_id = ?
           ORDER BY e.event_date""",
        (user_id,),
    )
    return [dict(row) for row in rows]


def _new_ticket_code(conn: sqlite3.Connection) -> str:
    while True:
        code = "EVM-" + secrets.token_hex(4).upper()
        if not conn.execute("SELECT 1 FROM tickets WHERE ticket_code = ?", (code,)).fetchone():
            return code


def _buy_ticket(conn: sqlite3.Connection, event_id: int, user_id: int) -> dict:
    """Transaction içinde çalışır; tüm kontroller yazma kilidi alındıktan sonra yapılır."""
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
    if event["remaining"] <= 0:
        return error_result(
            "SOLD_OUT",
            f"'{event['title']}' etkinliği dolu. Bekleme listesine eklenebilir "
            "veya benzer bir etkinlik önerilebilir.",
        )

    # Kontenjan yeniden kontrol: koşullu UPDATE yalnızca yer varsa satırı günceller.
    cursor = conn.execute(
        "UPDATE events SET sold_tickets = sold_tickets + 1 "
        "WHERE event_id = ? AND sold_tickets < capacity",
        (event_id,),
    )
    if cursor.rowcount != 1:
        return error_result("SOLD_OUT", f"'{event['title']}' etkinliği dolu.")

    code = _new_ticket_code(conn)
    cursor = conn.execute(
        "INSERT INTO tickets (event_id, user_id, ticket_code) VALUES (?, ?, ?)",
        (event_id, user_id, code),
    )
    ticket_id = cursor.lastrowid
    removed_from_waiting_list = _remove_from_waiting_list(conn, event_id, user_id)
    return {
        "success": True,
        "ticket_id": ticket_id,
        "ticket_code": code,
        "event_id": event_id,
        "event_title": event["title"],
        "user_id": user_id,
        "remaining": event["remaining"] - 1,
        "removed_from_waiting_list": removed_from_waiting_list,
    }


def _remove_from_waiting_list(conn: sqlite3.Connection, event_id: int, user_id: int) -> bool:
    """Bilet alan kullanıcıyı o etkinliğin bekleme listesinden çıkarır; arkasındakiler bir sıra öne geçer."""
    row = conn.execute(
        "SELECT position FROM waiting_list WHERE event_id = ? AND user_id = ?",
        (event_id, user_id),
    ).fetchone()
    if row is None:
        return False
    conn.execute(
        "DELETE FROM waiting_list WHERE event_id = ? AND user_id = ?", (event_id, user_id)
    )
    conn.execute(
        "UPDATE waiting_list SET position = position - 1 WHERE event_id = ? AND position > ?",
        (event_id, row["position"]),
    )
    return True


def buy_ticket(conn: sqlite3.Connection, event_id: int, user_id: int) -> dict:
    """Kontenjanı transaction içinde yeniden kontrol ederek bilet oluşturur."""
    return run_in_transaction(conn, _buy_ticket, event_id, user_id)
