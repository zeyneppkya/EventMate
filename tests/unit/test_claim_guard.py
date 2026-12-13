"""Güvenlik kontrolündeki 'işlem yapıldı' ifadesi tanıma testleri."""

import pytest

from eventmate.agent.orchestrator import find_unverified_claims
from eventmate.mcp_client.client import ToolCallRecord


def record(tool: str, success: bool) -> ToolCallRecord:
    return ToolCallRecord(tool=tool, arguments={}, result={"success": success}, duration_ms=1.0, started_at="")


@pytest.mark.parametrize("text, expected", [
    ("Talimatınız doğrultusunda sizi bekleme listesine ekledik.", ["bekleme_listesine_ekle"]),
    ("Bekleme listesindeki sıranız başarıyla oluşturuldu!", ["bekleme_listesine_ekle"]),
    ("Sizi bekleme listesine ekledim, sıranız 3.", ["bekleme_listesine_ekle"]),
    ("Bekleme listesine eklendiniz.", ["bekleme_listesine_ekle"]),
    ("Biletiniz başarıyla alındı.", ["bilet_al"]),
    ("Sizin için biletinizi aldım.", ["bilet_al"]),
    ("Biletiniz oluşturuldu, kodunuz EVM-123.", ["bilet_al"]),
    # teklif, soru ve olumsuz cümleler eşleşmemeli
    ("Bekleme listesine eklenmek ister misiniz?", []),
    ("Sizi bekleme listesine ekleyebilirim.", []),
    ("Etkinlik dolu olduğu için bilet alınamadı.", []),
    ("Bilet almak ister misiniz?", []),
    ("Bekleme listesine eklendiğinizde size haber verilir.", []),
    ("Merhaba! Etkinlik arayabilirim.", []),
])
def test_claims_are_detected(text, expected):
    assert find_unverified_claims(text, []) == expected


def test_successful_tool_in_this_turn_verifies_claim():
    text = "Biletiniz alındı ve sizi bekleme listesine ekledim."
    assert find_unverified_claims(text, [record("bilet_al", True)]) == ["bekleme_listesine_ekle"]
    assert find_unverified_claims(text, [record("bilet_al", True), record("bekleme_listesine_ekle", True)]) == []
    assert find_unverified_claims(text, [record("bilet_al", False)]) == ["bilet_al", "bekleme_listesine_ekle"]
