"""Bilet aracı: bilet_al."""

from typing import Annotated, Any

from pydantic import Field

from eventmate.database.repositories import ticket_repository
from eventmate.mcp_server.tools import run_with_db


def bilet_al(
    etkinlik_id: Annotated[int, Field(description="Bilet alınacak etkinliğin ID'si (event_id).")],
    kullanici_id: Annotated[int, Field(description="Bileti alan kullanıcının ID'si (user_id).")],
) -> dict[str, Any]:
    """Kullanıcı adına bir etkinliğe 1 adet bilet satın alır ve bilet kodunu döndürür.

    Bu araç geri alınamayan bir işlem yapar. Çağırmadan önce:
    1. Önce kontenjan_kontrol ile yer olduğundan emin ol ('can_buy' true olmalı).
    2. Etkinliği (ad, tarih, fiyat) kullanıcıya göster ve açık onayını al.
       Kullanıcı onay vermeden bu aracı çağırma.

    Kontenjan bu araç içinde transaction ile yeniden kontrol edilir; bu arada etkinlik
    dolduysa 'SOLD_OUT' hatası döner. O durumda bekleme_listesine_ekle veya
    benzer_etkinlik_oner ile devam et. Kullanıcı aynı etkinliğe ikinci bilet alamaz.
    Kullanıcı o etkinliğin bekleme listesindeyse bilet alınca listeden çıkarılır.
    Dönüş: {"success": true, "ticket_id", "ticket_code", "event_id", "event_title",
    "user_id", "remaining", "removed_from_waiting_list"}; hata durumunda
    {"success": false, "error": KOD, "message": açıklama}. Hata kodları:
    USER_NOT_FOUND, EVENT_NOT_FOUND, EVENT_NOT_ACTIVE, EVENT_IN_PAST, ALREADY_HAS_TICKET, SOLD_OUT.
    """
    return run_with_db(lambda conn: ticket_repository.buy_ticket(conn, etkinlik_id, kullanici_id))
