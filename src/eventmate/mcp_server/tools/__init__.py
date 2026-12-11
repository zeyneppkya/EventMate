"""MCP araçlarının ortak yardımcıları.

Araçlar SQL yazmaz; yalnızca repository fonksiyonlarını çağırır.
Her araç çağrısı kendi veritabanı bağlantısını açar ve kapatır.
"""

import logging
from contextlib import closing

from eventmate.database.connection import error_result, get_connection

logger = logging.getLogger(__name__)


def run_with_db(operation) -> dict:
    """operation(conn) fonksiyonunu yeni bir bağlantıyla çalıştırır.

    Beklenmeyen bir hata olursa exception dışarı sızmaz; LLM'in anlayabileceği
    {"success": False, "error": "INTERNAL_ERROR", "message": ...} sonucu döner.
    """
    try:
        with closing(get_connection()) as conn:
            return operation(conn)
    except Exception:
        # Ayrıntı stderr'e loglanır (stdio'da stdout protokole ayrılmıştır)
        logger.exception("Araç çalışırken beklenmeyen hata")
        return error_result(
            "INTERNAL_ERROR", "Veritabanı işlemi sırasında beklenmeyen bir hata oluştu. Daha sonra tekrar deneyin."
        )
