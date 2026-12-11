"""Bekleme listesi aracı: bekleme_listesine_ekle."""

from typing import Annotated, Any

from pydantic import Field

from eventmate.database.repositories import waitlist_repository
from eventmate.mcp_server.tools import run_with_db


def bekleme_listesine_ekle(
    etkinlik_id: Annotated[int, Field(description="Bekleme listesine girilecek dolu etkinliğin ID'si (event_id).")],
    kullanici_id: Annotated[int, Field(description="Listeye eklenecek kullanıcının ID'si (user_id).")],
) -> dict[str, Any]:
    """Dolu bir etkinlikte kullanıcıyı bekleme listesinin sonuna ekler ve sırasını döndürür.

    Yalnızca etkinlik doluysa kullan (kontenjan_kontrol sonucunda 'is_full' true).
    Kullanıcıya bekleme listesini önerip onayını aldıktan sonra çağır.
    Etkinlikte hâlâ yer varsa 'SEATS_AVAILABLE' hatası döner; o durumda bilet_al
    ile devam edilebilir. Kullanıcı zaten listedeyse 'ALREADY_IN_WAITING_LIST' hatası
    mevcut sırasıyla ('position') birlikte döner. Bileti olan kullanıcı listeye giremez.
    Dönüş: {"success": true, "waiting_id", "event_id", "event_title", "user_id", "position"};
    hata durumunda {"success": false, "error": KOD, "message": açıklama}. Hata kodları:
    USER_NOT_FOUND, EVENT_NOT_FOUND, EVENT_NOT_ACTIVE, EVENT_IN_PAST, ALREADY_HAS_TICKET,
    ALREADY_IN_WAITING_LIST, SEATS_AVAILABLE.
    """
    return run_with_db(lambda conn: waitlist_repository.add_to_waiting_list(conn, etkinlik_id, kullanici_id))
