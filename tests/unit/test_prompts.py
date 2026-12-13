"""Sistem prompt'u kuralları."""

from datetime import date

from eventmate.agent.prompts import build_system_prompt


def test_prompt_hides_event_ids_from_user_but_keeps_them_for_tools():
    prompt = build_system_prompt(1, "Ayşe Yılmaz", today=date(2026, 12, 13))
    assert "Cevaplarında etkinlik ID'si gösterme" in prompt
    assert "ID'sini \"(ID: 12)\" biçiminde ekle" not in prompt  # eski kural kaldırıldı
    assert "Etkinlik ID'leri yalnızca araç çağrıları içindir" in prompt
    assert "tarih ve şehirle ayırt" in prompt
    assert "2026-12-13" in prompt and "kullanici_id = 1" in prompt
