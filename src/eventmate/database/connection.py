"""SQLite bağlantı yardımcıları.

- DB_PATH .env dosyasından okunur; yoksa data/eventmate.db kullanılır.
- Her bağlantıda FOREIGN KEY kontrolü açılır ve satırlar sözlük gibi okunur.
"""

import os
import sqlite3
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

# src/eventmate/database/connection.py -> 3 klasör yukarısı proje kökü
PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
DEFAULT_DB_PATH = "data/eventmate.db"


def get_db_path() -> Path:
    """Veritabanı dosyasının yolunu döndürür (göreli yollar proje köküne göre çözülür)."""
    load_dotenv(PROJECT_ROOT / ".env")
    path = Path(os.getenv("DB_PATH") or DEFAULT_DB_PATH)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


def tr_lower(text):
    """Türkçe kurallarına uygun küçük harf (İ -> i, I -> ı). Şehir/kategori aramasında kullanılır."""
    if text is None:
        return None
    return str(text).replace("İ", "i").replace("I", "ı").lower()


def get_connection(db_path=None) -> sqlite3.Connection:
    """Yeni bir SQLite bağlantısı açar.

    isolation_level=None: otomatik commit modu. Birden fazla adımlı işlemlerde
    transaction'ı run_in_transaction() ile kendimiz açıp kapatıyoruz.
    """
    path = Path(db_path) if db_path is not None else get_db_path()
    conn = sqlite3.connect(path, isolation_level=None, timeout=5.0)
    conn.row_factory = sqlite3.Row  # row["title"] gibi erişim, dict(row) ile sözlüğe çevrilir
    conn.execute("PRAGMA foreign_keys = ON")
    conn.create_function("tr_lower", 1, tr_lower, deterministic=True)
    return conn


def now_str() -> str:
    """Şu anki yerel zaman, event_date ile aynı biçimde ('YYYY-MM-DD HH:MM')."""
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def run_in_transaction(conn: sqlite3.Connection, func, *args):
    """func(conn, *args) fonksiyonunu tek bir transaction içinde çalıştırır.

    BEGIN IMMEDIATE yazma kilidini en başta alır; bu sırada başka bir bağlantı
    veritabanına yazamaz. Böylece kontrol (ör. kalan yer) ile yazma arasında
    durum değişemez. Sonuç {"success": True} ise COMMIT, değilse ROLLBACK yapılır.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = func(conn, *args)
    except Exception:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT" if result.get("success") else "ROLLBACK")
    return result


def error_result(code: str, message: str) -> dict:
    """Exception yerine döndürülen standart hata sonucu."""
    return {"success": False, "error": code, "message": message}
