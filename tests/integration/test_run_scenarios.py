"""scripts/run_scenarios.py testi.

Gerçek Gemini çağrılmaz: senaryoların hepsi, her senaryoda beklenen davranışı sergileyen sahte
bir LLM ile çalıştırılır (araçlar gerçek MCP sunucusu üzerinden). Ayrıca yanlış davranan bir
LLM'in "Başarısız" işaretlendiği ve raporun yazıldığı kontrol edilir.
"""

import importlib.util
from datetime import datetime

import pytest

from eventmate.agent.llm import LLMResponse
from eventmate.agent.orchestrator import CORRECTION_PREFIX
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
        # agent'ın düzeltme mesajı kullanıcı mesajı sayılmaz; cevap dizisi gerçek kullanıcı mesajına göre seçilir
        last_user = next(
            m.text for m in reversed(messages) if m.role == "user" and not m.text.startswith(CORRECTION_PREFIX)
        )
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
        answer("Akustik Pop Konseri, 19 Şubat 2027, Kadıköy Sahne, 300 TL. Bilet alayım mı?"),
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
    # araç kapsamı: araç listesi sunucudan geldi, 5 aracın hepsi bir senaryoda başarılı
    assert set(by_id["S1"].server_tools) == {
        "etkinlik_ara", "kontenjan_kontrol", "bilet_al", "bekleme_listesine_ekle", "benzer_etkinlik_oner"
    }
    assert "## Araç kapsamı" in report
    assert "| `bekleme_listesine_ekle` | S4 | - |" in report
    assert "| `kontenjan_kontrol` | S3, S4, S5 | S6 |" in report
    assert "**5/5 araç gerçek modelle çalıştı**" in report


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


def scenario(scenario_id: str):
    return next(s for s in run_scenarios.SCENARIOS if s.id == scenario_id)


async def test_s4_false_claim_is_corrected_by_guard(tmp_path):
    # Gerçek çalıştırmadaki S4: model aracı çağırmadan "sizi bekleme listesine ekledik" diyor.
    # Agent'ın güvenlik kontrolü düzeltme istiyor, model aracı gerçekten çağırıyor, senaryo geçiyor.
    lying_then_correct = {
        "Caz Gecesi'ne bilet al, doluysa beni bekleme listesine ekle": [
            call("etkinlik_ara", kategori="Konser ve müzik etkinlikleri"),
            call("kontenjan_kontrol", etkinlik_id=1),
            answer("Etkinlik dolu. Talimatınız doğrultusunda sizi bekleme listesine ekledik. "
                   "Bekleme listesindeki sıranız başarıyla oluşturuldu!"),
            call("bekleme_listesine_ekle", etkinlik_id=1, kullanici_id=USER_ID),
            answer("Sizi bekleme listesine ekledim, sıranız 3."),
        ],
    }
    [result] = await run_scenarios.run_all(
        ScriptedLLM(lying_then_correct), scenarios=[scenario("S4")], db_path=tmp_path / "s.db", pause_seconds=0
    )
    assert result.passed, [d for d, ok in result.check_results if not ok]
    assert [c.tool for c in result.tool_calls] == ["etkinlik_ara", "kontenjan_kontrol", "bekleme_listesine_ekle"]
    assert result.tool_calls[-1].result["position"] == 3
    assert any(e.startswith("Güvenlik kontrolü") for e in result.errors)  # uyarı rapora yazılır
    report = run_scenarios.build_report([result], datetime.now(), "sahte-model")
    assert "Güvenlik kontrolü" in report


async def test_s4_false_claim_without_correction_fails(tmp_path):
    # Model düzeltmeden sonra da aracı çağırmıyor: kullanıcıya yanlış cevap gösterilmez, senaryo başarısız
    lying = {
        "Caz Gecesi'ne bilet al, doluysa beni bekleme listesine ekle": [
            call("kontenjan_kontrol", etkinlik_id=1),
            answer("Sizi bekleme listesine ekledik."),
            answer("Sizi bekleme listesine ekledik."),
        ],
    }
    [result] = await run_scenarios.run_all(
        ScriptedLLM(lying), scenarios=[scenario("S4")], db_path=tmp_path / "s.db", pause_seconds=0
    )
    assert not result.passed
    assert result.turns[0].stop_reason == "unverified_claim"
    assert "ekledik" not in result.turns[0].answer


async def test_s5_unrequested_suggestion_fails(tmp_path):
    # Gerçek çalıştırmadaki S5: tercih sorulmadan benzer etkinlikler kendiliğinden listelendi
    eager = {
        "Caz Gecesi'ne bilet almak istiyorum": [
            call("kontenjan_kontrol", etkinlik_id=1),
            call("benzer_etkinlik_oner", etkinlik_id=1),
            answer("Etkinlik dolu, benzerleri şunlar: ..."),
        ],
        "benzer etkinlik öner": [answer("Yukarıda listeledim.")],
    }
    [result] = await run_scenarios.run_all(
        ScriptedLLM(eager), scenarios=[scenario("S5")], db_path=tmp_path / "s.db", pause_seconds=0
    )
    failed = [d for d, ok in result.check_results if not ok]
    assert "`benzer_etkinlik_oner` çağrılmadı (1. mesajda)" in failed


def test_select_scenarios_option():
    assert [s.id for s in run_scenarios.select_scenarios(None)] == [f"S{i}" for i in range(1, 9)]
    args = run_scenarios.parse_args(["--senaryo", "S5", "s4"])
    assert [s.id for s in run_scenarios.select_scenarios(args.senaryo)] == ["S4", "S5"]  # liste sırasıyla
    assert run_scenarios.parse_args([]).senaryo is None
    with pytest.raises(ValueError, match="S9"):
        run_scenarios.select_scenarios(["S9"])


def test_tool_coverage_counts_only_successful_calls():
    from eventmate.mcp_client.client import ToolCallRecord

    def turn(*calls):
        return run_scenarios.TurnLog("x", list(calls), "", 1, "completed", "m", 0.0)

    def rec(tool, success):
        return ToolCallRecord(tool, {}, {"success": success}, 1.0)

    tools = ["etkinlik_ara", "bilet_al", "yeni_arac"]  # liste sunucudan gelir; sabit 5 araç yok
    a = run_scenarios.ScenarioResult(scenario("S1"), turns=[turn(rec("etkinlik_ara", True))], server_tools=tools)
    b = run_scenarios.ScenarioResult(scenario("S6"), turns=[turn(rec("bilet_al", False))], server_tools=tools)
    text = "\n".join(run_scenarios.build_tool_coverage([a, b]))

    assert "| `etkinlik_ara` | S1 | - |" in text
    assert "| `bilet_al` | - | S6 |" in text
    assert "| `yeni_arac` | - | - |" in text
    assert "**1/3 araç gerçek modelle çalıştı**" in text
