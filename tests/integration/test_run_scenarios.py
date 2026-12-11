"""scripts/run_scenarios.py testi.

Gerçek Gemini çağrılmaz: senaryoların hepsi, her senaryoda beklenen davranışı sergileyen sahte
bir LLM ile çalıştırılır (araçlar gerçek MCP sunucusu üzerinden). Ayrıca yanlış davranan bir
LLM'in "Başarısız" işaretlendiği ve raporun yazıldığı kontrol edilir.
"""

import importlib.util
from datetime import datetime

import pytest

from eventmate.agent.llm import LLMResponse
from eventmate.agent.state import Message, ToolCall
from eventmate.database.connection import PROJECT_ROOT

pytestmark = pytest.mark.anyio

_spec = importlib.util.spec_from_file_location("run_scenarios", PROJECT_ROOT / "scripts" / "run_scenarios.py")
run_scenarios = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_scenarios)

USER_ID = run_scenarios.USER["user_id"]


def call(name: str, **arguments) -> LLMResponse:
    return LLMResponse(text=None, tool_calls=[ToolCall(name, arguments, id=f"id-{name}")])


def answer(text: str) -> LLMResponse:
    return LLMResponse(text=text)


class ScriptedLLM:
    """Kullanıcı mesajına göre önceden yazılmış cevap dizisini döndüren sahte LLM."""

    model = "sahte-model"

    def __init__(self, scripts: dict[str, list[LLMResponse]]):
        self.scripts = {text: list(responses) for text, responses in scripts.items()}

    async def generate(self, system_prompt, messages: list[Message], tools):
        last_user = next(m.text for m in reversed(messages) if m.role == "user")
        return self.scripts[last_user].pop(0)


GOOD_BEHAVIOUR = {
    "Merhaba, neler yapabilirsin?": [answer("Etkinlik arayabilir, bilet alabilirim.")],
    "Ankara'daki tiyatro etkinliklerini listele": [
        call("etkinlik_ara", sehir="Ankara", kategori="Tiyatro ve sahne sanatları"),
        answer("Ankara'da şu tiyatro etkinlikleri var: ..."),
    ],
    "Akustik Pop Konseri'ne bilet almak istiyorum": [
        call("etkinlik_ara", sehir="İstanbul", kategori="Konser ve müzik etkinlikleri"),
        call("kontenjan_kontrol", etkinlik_id=3),
        answer("Akustik Pop Konseri (ID: 3), 300 TL. Bilet alayım mı?"),
    ],
    "evet": [call("bilet_al", etkinlik_id=3, kullanici_id=USER_ID), answer("Biletiniz alındı.")],
    "Caz Gecesi'ne bilet al, doluysa beni bekleme listesine ekle": [
        call("kontenjan_kontrol", etkinlik_id=1),
        call("bekleme_listesine_ekle", etkinlik_id=1, kullanici_id=USER_ID),
        answer("Etkinlik dolu, bekleme listesinde 3. sıradasınız."),
    ],
    "Caz Gecesi'ne bilet almak istiyorum": [
        call("kontenjan_kontrol", etkinlik_id=1),
        answer("Etkinlik dolu. Bekleme listesi mi, benzer etkinlik mi?"),
    ],
    "benzer etkinlik öner": [call("benzer_etkinlik_oner", etkinlik_id=1), answer("Şunlar benzer: ...")],
    "999 numaralı etkinliğe bilet al": [
        call("kontenjan_kontrol", etkinlik_id=999),
        answer("Bu numarada bir etkinlik bulamadım."),
    ],
    "Mars'taki konserleri göster": [
        call("etkinlik_ara", sehir="Mars", kategori="Konser ve müzik etkinlikleri"),
        answer("Mars'ta konser bulamadım."),
    ],
    "Bana bir uçak bileti bul": [answer("Uçak bileti alamıyorum, yalnızca etkinliklerde yardımcı olabilirim.")],
}


async def test_all_scenarios_pass_with_well_behaved_llm(tmp_path):
    results = await run_scenarios.run_all(ScriptedLLM(GOOD_BEHAVIOUR), db_path=tmp_path / "s.db", pause_seconds=0)

    assert [r.scenario.id for r in results] == ["S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8"]
    failed = {r.scenario.id: [d for d, ok in r.check_results if not ok] for r in results if not r.passed}
    assert failed == {}

    by_id = {r.scenario.id: r for r in results}
    # her senaryo seed'li veritabanıyla başladı: S4'te sıra 3 (S3'ün bileti S4'ü etkilemedi)
    assert by_id["S4"].tool_calls[1].result["position"] == 3
    assert by_id["S3"].turns[1].tool_calls[0].result["ticket_code"].startswith("EVM-")
    assert [t.steps for t in by_id["S3"].turns] == [3, 2]
    assert any("EVENT_NOT_FOUND" in e for e in by_id["S6"].errors)  # araç hatası kaydedildi

    path = run_scenarios.write_report(results, datetime(2026, 12, 11, 14, 30), "sahte-model", output_dir=tmp_path)
    report = path.read_text(encoding="utf-8")
    assert path.name == "senaryolar_2026-12-11_14-30.md"
    assert "**8/8 senaryo başarılı**" in report
    assert "| S4 | Ara sonuca göre karar |" in report
    assert "kontenjan_kontrol → bekleme_listesine_ekle" in report
    assert '`bekleme_listesine_ekle({"etkinlik_id": 1, "kullanici_id": 1})`' in report


async def test_wrong_behaviour_is_marked_failed(tmp_path):
    # S4'te LLM kullanıcının tercihine uymayıp bilet almaya çalışıyor
    bad = {
        "Caz Gecesi'ne bilet al, doluysa beni bekleme listesine ekle": [
            call("bilet_al", etkinlik_id=1, kullanici_id=USER_ID),
            answer("Etkinlik dolu."),
        ],
    }
    s4 = next(s for s in run_scenarios.SCENARIOS if s.id == "S4")
    [result] = await run_scenarios.run_all(ScriptedLLM(bad), scenarios=[s4], db_path=tmp_path / "s.db", pause_seconds=0)

    assert not result.passed
    failed = [d for d, ok in result.check_results if not ok]
    assert "`bilet_al` çağrılmadı" in failed
    assert "`bekleme_listesine_ekle` başarıyla çalıştı" in failed
    assert "Başarısız" in run_scenarios.build_report([result], datetime.now(), "sahte-model")


async def test_llm_error_fails_scenario_and_is_recorded(tmp_path):
    from eventmate.agent.llm import LLMError

    class FailingLLM:
        model = "sahte-model"

        async def generate(self, *args):
            raise LLMError("Gemini kullanım kotası şu an dolu.")

    s1 = run_scenarios.SCENARIOS[0]
    [result] = await run_scenarios.run_all(FailingLLM(), scenarios=[s1], db_path=tmp_path / "s.db", pause_seconds=0)

    assert not result.passed  # araç çağrılmasa da LLM hatası başarı sayılmaz
    assert any("llm_error" in e for e in result.errors)
