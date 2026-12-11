"""Etkinlik araçları: etkinlik_ara, kontenjan_kontrol, benzer_etkinlik_oner.

Fonksiyonun docstring'i aracın açıklaması, Field(description=...) ise parametre
açıklaması olarak LLM'e gönderilir. LLM hangi aracı seçeceğine bunlara bakar.
"""

from datetime import date
from typing import Annotated, Any

from pydantic import Field

from eventmate.database.connection import error_result, now_str, tr_lower
from eventmate.database.repositories import event_repository
from eventmate.mcp_server.tools import run_with_db

# schema.sql'deki CHECK ile birebir aynı 8 kategori
CATEGORIES = [
    "Konser ve müzik etkinlikleri",
    "Tiyatro ve sahne sanatları",
    "Spor etkinlikleri",
    "Eğitim ve seminerler",
    "Teknoloji ve yazılım etkinlikleri",
    "Atölyeler",
    "Festival ve fuarlar",
    "Üniversite ve kulüp etkinlikleri",
]
_CATEGORY_LOOKUP = {tr_lower(c): c for c in CATEGORIES}


# --- Girdi kontrolleri: hatalıysa hata sonucu, değilse None döner ---

def _parse_day(value: str, field: str) -> tuple[date | None, dict | None]:
    try:
        return date.fromisoformat(value), None
    except (TypeError, ValueError):
        return None, error_result(
            "INVALID_DATE", f"'{field}' geçersiz: '{value}'. Tarih 'YYYY-AA-GG' biçiminde olmalı (ör. 2027-03-15)."
        )


def _check_range(value: float, field: str, low: float, high: float | None = None) -> dict | None:
    if value < low or (high is not None and value > high):
        limit_text = f"{low} ile {high} arasında" if high is not None else f"en az {low}"
        return error_result("INVALID_PARAMETER", f"'{field}' {limit_text} olmalı (verilen: {value}).")
    return None


# --- Araçlar ---

def etkinlik_ara(
    kategori: Annotated[
        str | None,
        Field(description="Etkinlik kategorisi. Yalnızca araç açıklamasındaki 8 kategoriden biri. Boş bırakılırsa tüm kategoriler."),
    ] = None,
    sehir: Annotated[
        str | None,
        Field(description="Şehir adı (ör. 'İstanbul', 'Ankara', 'İzmir'). Büyük/küçük harf fark etmez."),
    ] = None,
    baslangic_tarihi: Annotated[
        str | None,
        Field(description="Bu tarihten (dahil) itibaren olan etkinlikler. Biçim: 'YYYY-AA-GG'."),
    ] = None,
    bitis_tarihi: Annotated[
        str | None,
        Field(description="Bu tarihe (dahil) kadar olan etkinlikler. Biçim: 'YYYY-AA-GG'. Geçmiş bir tarih olamaz."),
    ] = None,
    max_fiyat: Annotated[
        float | None,
        Field(description="Bilet fiyatı için üst sınır (TL). 0 verilirse yalnızca ücretsiz etkinlikler."),
    ] = None,
    sadece_musait: Annotated[
        bool,
        Field(description="true ise yalnızca hâlâ yeri olan (dolu olmayan) etkinlikler döner."),
    ] = False,
    limit: Annotated[int, Field(description="En fazla kaç sonuç dönsün (1-50).")] = 10,
) -> dict[str, Any]:
    """Kategori, şehir, tarih aralığı ve bütçeye göre aktif ve tarihi geçmemiş etkinlikleri arar.

    Kullanıcı bir etkinlik aradığında, önerdiğinde veya bilet almak istediği etkinliğin
    ID'sini bilmediğinde bu aracı kullan. Tüm filtreler isteğe bağlıdır; yalnızca kullanıcının
    belirttiği kriterleri gönder. İptal edilmiş ve geçmiş etkinlikler listelenmez.

    Geçerli kategoriler (birebir bu adlarla):
    - Konser ve müzik etkinlikleri
    - Tiyatro ve sahne sanatları
    - Spor etkinlikleri
    - Eğitim ve seminerler
    - Teknoloji ve yazılım etkinlikleri
    - Atölyeler
    - Festival ve fuarlar
    - Üniversite ve kulüp etkinlikleri

    Her etkinlikte 'remaining' alanı kalan yer sayısıdır (0 ise etkinlik dolu).
    Dönüş: {"success": true, "count": N, "events": [...]}; hata durumunda
    {"success": false, "error": KOD, "message": açıklama}.
    """
    # Kategori: Türkçe büyük/küçük harf farkı gözetmeden resmi ada çevrilir
    if kategori:
        canonical = _CATEGORY_LOOKUP.get(tr_lower(kategori.strip()))
        if canonical is None:
            return error_result(
                "INVALID_CATEGORY",
                f"'{kategori}' geçerli bir kategori değil. Geçerli kategoriler: {', '.join(CATEGORIES)}.",
            )
        kategori = canonical

    start = end = None
    if baslangic_tarihi:
        start, err = _parse_day(baslangic_tarihi, "baslangic_tarihi")
        if err:
            return err
    if bitis_tarihi:
        end, err = _parse_day(bitis_tarihi, "bitis_tarihi")
        if err:
            return err
        if end < date.today():
            return error_result(
                "PAST_DATE", f"bitis_tarihi ({bitis_tarihi}) geçmişte kalıyor. Geçmiş etkinlikler için arama yapılamaz."
            )
    if start and end and start > end:
        return error_result("INVALID_DATE", "baslangic_tarihi, bitis_tarihi'nden sonra olamaz.")

    if max_fiyat is not None and (err := _check_range(max_fiyat, "max_fiyat", 0)):
        return err
    if err := _check_range(limit, "limit", 1, 50):
        return err

    def operation(conn):
        events = event_repository.search_events(
            conn,
            category=kategori,
            city=sehir.strip() if sehir else None,
            date_from=baslangic_tarihi,
            date_to=bitis_tarihi,
            max_price=max_fiyat,
            only_available=sadece_musait,
            limit=limit,
        )
        result = {"success": True, "count": len(events), "events": events}
        if not events:
            result["message"] = "Kriterlere uyan etkinlik bulunamadı. Filtreleri gevşetmeyi deneyebilirsin."
        return result

    return run_with_db(operation)


def kontenjan_kontrol(
    etkinlik_id: Annotated[int, Field(description="Kontenjanı sorulan etkinliğin ID'si (etkinlik_ara sonucundaki event_id).")],
) -> dict[str, Any]:
    """Bir etkinliğin kalan yer sayısını ve bilet alınıp alınamayacağını döndürür.

    Bilet almadan önce mutlaka bu aracı çağır. Sonuçtaki 'can_buy' true ise bilet_al
    ile devam edilebilir. 'is_full' true ise etkinlik doludur: kullanıcıya bekleme
    listesine eklenmeyi (bekleme_listesine_ekle) veya benzer etkinlikleri
    (benzer_etkinlik_oner) öner. Etkinlik iptal edilmiş ya da tarihi geçmişse 'can_buy' false olur.
    Dönüş: {"success": true, "event_id", "title", "status", "event_date", "capacity",
    "sold_tickets", "remaining", "is_full", "can_buy", "message"}; hata durumunda
    {"success": false, "error": KOD, "message": açıklama}.
    """

    def operation(conn):
        event = event_repository.get_event_by_id(conn, etkinlik_id)
        if event is None:
            return error_result("EVENT_NOT_FOUND", f"Etkinlik bulunamadı (etkinlik_id={etkinlik_id}).")

        is_full = event["remaining"] <= 0
        is_past = event["event_date"] < now_str()
        if event["status"] != "aktif":
            message = f"Etkinlik aktif değil (durum: {event['status']}); bilet alınamaz."
        elif is_past:
            message = "Etkinliğin tarihi geçmiş; bilet alınamaz."
        elif is_full:
            message = "Etkinlik dolu. Bekleme listesi veya benzer etkinlik önerilebilir."
        else:
            message = f"Etkinlikte {event['remaining']} yer var; bilet alınabilir."

        return {
            "success": True,
            "event_id": event["event_id"],
            "title": event["title"],
            "status": event["status"],
            "event_date": event["event_date"],
            "capacity": event["capacity"],
            "sold_tickets": event["sold_tickets"],
            "remaining": event["remaining"],
            "is_full": is_full,
            "can_buy": event["status"] == "aktif" and not is_past and not is_full,
            "message": message,
        }

    return run_with_db(operation)


def benzer_etkinlik_oner(
    etkinlik_id: Annotated[int, Field(description="Alternatifi aranan etkinliğin ID'si (genellikle dolu olan etkinlik).")],
    gun_araligi: Annotated[
        int, Field(description="Farklı kategorideki etkinlikler için tarih yakınlığı: ± kaç gün (0-60).")
    ] = 7,
    limit: Annotated[int, Field(description="En fazla kaç öneri dönsün (1-20).")] = 5,
) -> dict[str, Any]:
    """Verilen etkinliğe benzeyen, yeri olan alternatif etkinlikleri önerir.

    Bir etkinlik doluysa, iptal edildiyse ya da kullanıcı alternatif istediğinde kullan.
    Öneriler aynı kategorideki veya ±gun_araligi gün içindeki aktif etkinliklerdir;
    önce aynı kategori, sonra aynı şehir, sonra tarihe yakınlık önceliklidir.
    Önerilerin hepsinde yer vardır ('remaining' > 0). Her öneride 'same_category',
    'same_city' ve 'day_diff' (gün farkı) alanları bulunur.
    Dönüş: {"success": true, "reference_event": {...}, "count": N, "events": [...]};
    hata durumunda {"success": false, "error": KOD, "message": açıklama}.
    """
    if err := _check_range(gun_araligi, "gun_araligi", 0, 60):
        return err
    if err := _check_range(limit, "limit", 1, 20):
        return err

    def operation(conn):
        reference = event_repository.get_event_by_id(conn, etkinlik_id)
        if reference is None:
            return error_result("EVENT_NOT_FOUND", f"Etkinlik bulunamadı (etkinlik_id={etkinlik_id}).")
        events = event_repository.find_similar_events(conn, etkinlik_id, days_window=gun_araligi, limit=limit)
        result = {
            "success": True,
            "reference_event": {
                key: reference[key] for key in ("event_id", "title", "category", "city", "event_date", "remaining")
            },
            "count": len(events),
            "events": events,
        }
        if not events:
            result["message"] = "Yeri olan benzer bir etkinlik bulunamadı."
        return result

    return run_with_db(operation)
