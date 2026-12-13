"""Agent döngüsü testleri.

LLM sahtedir (gerçek Gemini API çağrılmaz); araçlar ise gerçek MCP sunucusu üzerinden
(alt süreç + stdio) seed edilmiş geçici veritabanında çalışır.
"""

from collections.abc import Callable

import pytest

from eventmate.agent.llm import LLMError, LLMResponse
from eventmate.agent.orchestrator import CORRECTION_PREFIX, UNVERIFIED_CLAIM_MESSAGE, Agent
from eventmate.agent.state import Message, ToolCall
from eventmate.mcp_client.client import EventMateClient

pytestmark = pytest.mark.anyio


class FakeLLM:
    """Sahte LLM. Her adımda script(messages) çağrılır ve dönen cevap LLM cevabı sayılır.

    Script, geçmişteki araç sonuçlarına bakarak karar verebilir; böylece
    orchestrator'ın ara sonuçları LLM'e geri verdiği de test edilir.
    """

    def __init__(self, script: Callable[[list[Message]], LLMResponse] | list[LLMResponse]):
        self.script = script
        self.calls: list[dict] = []  # her generate çağrısında LLM'e verilenler

    async def generate(self, system_prompt, messages, tools):
        self.calls.append({"system_prompt": system_prompt, "messages": list(messages), "tools": tools})
        if callable(self.script):
            return self.script(messages)
        return self.script.pop(0)


def call(name: str, **arguments) -> LLMResponse:
    return LLMResponse(text=None, tool_calls=[ToolCall(name, arguments, id=f"id-{name}")])


def answer(text: str) -> LLMResponse:
    return LLMResponse(text=text)


def last_tool_result(messages: list[Message]) -> dict:
    tool_messages = [m for m in messages if m.role == "tool"]
    return tool_messages[-1].tool_results[-1].result


@pytest.fixture
async def mcp(db_path):
    async with EventMateClient(env={"DB_PATH": str(db_path)}) as client:
        yield client


def make_agent(llm, mcp, **kwargs) -> Agent:
    return Agent(llm, mcp, user_id=4, user_name="Can Öztürk", **kwargs)


# --- Tool discovery ve prompt ---

async def test_tools_come_from_mcp_and_user_is_in_prompt(mcp):
    llm = FakeLLM([answer("Merhaba!")])
    agent = make_agent(llm, mcp)
    await agent.run_turn("selam")

    tool_names = {t["name"] for t in llm.calls[0]["tools"]}
    assert tool_names == {"etkinlik_ara", "kontenjan_kontrol", "bilet_al", "bekleme_listesine_ekle", "benzer_etkinlik_oner"}
    assert "kullanici_id = 4" in llm.calls[0]["system_prompt"]
    assert "Can Öztürk" in llm.calls[0]["system_prompt"]


# --- Senaryo 1: araçsız cevap ---

async def test_answer_without_tools(mcp):
    llm = FakeLLM([answer("EventMate etkinlik bulmanıza ve bilet almanıza yardım eder.")])
    result = await make_agent(llm, mcp).run_turn("Sen ne yapıyorsun?")

    assert result.stop_reason == "completed"
    assert result.steps == 1
    assert result.tool_calls == []
    assert mcp.call_log == []
    assert "yardım" in result.text


# --- Senaryo 2: tek araç ---

async def test_single_tool(mcp):
    def script(messages):
        if messages[-1].role == "user":
            return call("etkinlik_ara", kategori="Atölyeler", sehir="İstanbul")
        found = last_tool_result(messages)
        return answer(f"{found['count']} atölye buldum.")

    llm = FakeLLM(script)
    result = await make_agent(llm, mcp).run_turn("İstanbul'da atölye var mı?")

    assert [r.tool for r in result.tool_calls] == ["etkinlik_ara"]
    assert result.tool_calls[0].arguments == {"kategori": "Atölyeler", "sehir": "İstanbul"}
    assert result.steps == 2
    assert result.text == "3 atölye buldum."
    # ikinci LLM çağrısında araç sonucu geçmişte yer alıyor
    assert llm.calls[1]["messages"][-1].role == "tool"


# --- Senaryo 3: çok araç (ara, kontrol et, onaylı bilet al) ---

async def test_multiple_tools_across_turns(mcp):
    agent = make_agent(FakeLLM([
        call("etkinlik_ara", sehir="İstanbul", kategori="Konser ve müzik etkinlikleri"),
        call("kontenjan_kontrol", etkinlik_id=3),
        answer("Akustik Pop Konseri'nde yer var, 300 TL. Bilet alayım mı?"),
        call("bilet_al", etkinlik_id=3, kullanici_id=4),
        answer("Biletiniz alındı."),
    ]), mcp)

    first = await agent.run_turn("İstanbul'da konser bul, Akustik Pop için yer var mı?")
    assert [r.tool for r in first.tool_calls] == ["etkinlik_ara", "kontenjan_kontrol"]
    assert first.tool_calls[1].result["can_buy"] is True

    second = await agent.run_turn("Evet, al.")  # kullanıcı onayı ayrı turda
    assert [r.tool for r in second.tool_calls] == ["bilet_al"]  # turluk liste sıfırlandı
    assert second.tool_calls[0].result["success"] is True
    assert [r.tool for r in mcp.call_log] == ["etkinlik_ara", "kontenjan_kontrol", "bilet_al"]
    # konuşma geçmişi turlar arasında korunuyor
    assert [m.role for m in agent.state.messages if m.role == "user"] == ["user", "user"]


# --- Senaryo 4: ara sonuca göre karar (dolu etkinlik) ---

def deciding_script(messages: list[Message]) -> LLMResponse:
    """Kullanıcı 'doluysa bekleme listesine ekle' demiş gibi davranan karar mantığı."""
    if messages[-1].role == "user":
        event_id = int(messages[-1].text.split()[0])
        return call("kontenjan_kontrol", etkinlik_id=event_id)
    result = last_tool_result(messages)
    if "can_buy" in result:  # kontenjan sonucu geldi: karar anı
        if result["is_full"]:
            return call("bekleme_listesine_ekle", etkinlik_id=result["event_id"], kullanici_id=4)
        return call("bilet_al", etkinlik_id=result["event_id"], kullanici_id=4)
    return answer("İşlem tamam.")


async def test_full_event_goes_to_waiting_list(mcp):
    result = await make_agent(FakeLLM(deciding_script), mcp).run_turn("1 numaralı etkinliğe bilet al, doluysa bekleme listesine ekle")
    assert [r.tool for r in result.tool_calls] == ["kontenjan_kontrol", "bekleme_listesine_ekle"]
    assert result.tool_calls[1].result["position"] == 3


async def test_available_event_goes_to_ticket(mcp):
    result = await make_agent(FakeLLM(deciding_script), mcp).run_turn("3 numaralı etkinliğe bilet al, doluysa bekleme listesine ekle")
    assert [r.tool for r in result.tool_calls] == ["kontenjan_kontrol", "bilet_al"]
    assert result.tool_calls[1].result["ticket_code"].startswith("EVM-")


async def test_full_event_suggests_similar(mcp):
    llm = FakeLLM([
        call("kontenjan_kontrol", etkinlik_id=1),
        call("benzer_etkinlik_oner", etkinlik_id=1),
        answer("Etkinlik dolu; benzer etkinlikler önerdim."),
    ])
    result = await make_agent(llm, mcp).run_turn("1 numaralı etkinlik doluysa benzerini öner")
    assert [r.tool for r in result.tool_calls] == ["kontenjan_kontrol", "benzer_etkinlik_oner"]
    assert result.tool_calls[0].result["is_full"] is True
    assert result.tool_calls[1].result["count"] > 0


# --- Senaryo 5: araç hatası ve düzeltip tekrar deneme ---

async def test_tool_error_then_corrected_retry(mcp):
    def script(messages):
        if messages[-1].role == "user":
            return call("etkinlik_ara", kategori="Konser")  # geçersiz kategori
        result = last_tool_result(messages)
        if result.get("error") == "INVALID_CATEGORY":
            return call("etkinlik_ara", kategori="Konser ve müzik etkinlikleri")
        return answer(f"{result['count']} konser buldum.")

    result = await make_agent(FakeLLM(script), mcp).run_turn("konser ara")
    assert [r.result.get("error") for r in result.tool_calls] == ["INVALID_CATEGORY", None]
    assert result.stop_reason == "completed"


async def test_failed_tool_calls_do_not_break_the_loop(mcp):
    llm = FakeLLM([
        call("olmayan_arac", x=1),
        call("kontenjan_kontrol", etkinlik_id="abc"),
        call("bilet_al", etkinlik_id=9999, kullanici_id=4),
        answer("İşlem yapılamadı, özür dilerim."),
    ])
    result = await make_agent(llm, mcp).run_turn("bilet al")
    assert [r.result["error"] for r in result.tool_calls] == ["UNKNOWN_TOOL", "TOOL_REJECTED", "EVENT_NOT_FOUND"]
    assert result.stop_reason == "completed"
    # hata sonuçları da LLM'e geri verildi
    assert llm.calls[-1]["messages"][-1].tool_results[0].result["error"] == "EVENT_NOT_FOUND"


# --- Senaryo 6: adım sınırı ---

async def test_step_limit(mcp):
    llm = FakeLLM(lambda messages: call("kontenjan_kontrol", etkinlik_id=2))  # hiç bitirmeyen LLM
    agent = make_agent(llm, mcp)
    result = await agent.run_turn("döngüye gir")

    assert result.stop_reason == "max_steps"
    assert result.steps == 8 and len(llm.calls) == 8
    assert len(result.tool_calls) == 8
    assert "8 adımda" in result.text
    assert agent.state.messages[-1].role == "model"  # geçmiş tutarlı kaldı


# --- LLM hatası ---

async def test_llm_error_returns_user_message(mcp):
    class FailingLLM:
        async def generate(self, *args):
            raise LLMError("Gemini kullanım kotası şu an dolu.")

    agent = make_agent(FailingLLM(), mcp)
    result = await agent.run_turn("konser ara")
    assert result.stop_reason == "llm_error"
    assert result.text == "Gemini kullanım kotası şu an dolu."
    assert agent.state.messages[-1].role == "model"


async def test_on_tool_call_callback_receives_each_call(mcp):
    seen = []
    llm = FakeLLM([call("kontenjan_kontrol", etkinlik_id=1), call("benzer_etkinlik_oner", etkinlik_id=1), answer("tamam")])
    await make_agent(llm, mcp).run_turn("x", on_tool_call=lambda record: seen.append(record.tool))
    assert seen == ["kontenjan_kontrol", "benzer_etkinlik_oner"]


# --- Gemini takılınca yedek modelle devam (sahte Gemini, gerçek MCP) ---

async def test_agent_continues_with_fallback_model_when_gemini_hangs(mcp):
    import anyio
    from types import SimpleNamespace

    from google.genai import types

    from eventmate.agent.llm import GeminiLLM

    def reply(*parts):
        return types.GenerateContentResponse(
            candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)))]
        )

    outcomes = {
        "ana": ["HANG", "HANG"],
        "yedek": [
            reply(types.Part(function_call=types.FunctionCall(name="benzer_etkinlik_oner", args={"etkinlik_id": 1}))),
            reply(types.Part(text="Benzer etkinlikleri listeledim.")),
        ],
    }
    calls = []

    async def generate_content(*, model, contents, config):
        calls.append(model)
        outcome = outcomes[model].pop(0)
        if outcome == "HANG":
            await anyio.sleep(60)  # cevap vermeyen Gemini
        return outcome

    events = []
    llm = GeminiLLM(api_key="test", model="ana", fallback_models=["yedek"], timeout_seconds=0.3,
                    retry_delay=0, on_event=events.append)
    llm._client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))

    result = await make_agent(llm, mcp).run_turn("1 numaralı etkinliğe benzer ne var?")

    assert result.stop_reason == "completed"
    assert result.text == "Benzer etkinlikleri listeledim."
    assert [r.tool for r in result.tool_calls] == ["benzer_etkinlik_oner"]
    assert calls == ["ana", "ana", "yedek", "yedek"]  # ikinci adım doğrudan yedeğe gitti
    assert any("tekrar deneniyor" in e for e in events)
    assert any("Yedek modele geçiliyor: yedek" in e for e in events)


# --- Güvenlik kontrolü: araç çağrılmadan "işlem yapıldı" denmesi (gerçek çalıştırmadaki S4 hatası) ---

S4_FALSE_CLAIM = (
    "Maalesef Caz Gecesi dolu olduğu için bilet alınamadı. Talimatınız doğrultusunda sizi bekleme "
    "listesine ekledik. Bekleme listesindeki sıranız başarıyla oluşturuldu!"
)


async def test_false_waitlist_claim_triggers_correction_and_tool_is_really_called(mcp):
    # S4'ün gerçek çalıştırmadaki hâli: kontenjan_kontrol -> araç çağırmadan "ekledik" cevabı.
    # Düzeltme mesajından sonra LLM aracı gerçekten çağırıyor.
    llm = FakeLLM([
        call("kontenjan_kontrol", etkinlik_id=1),
        answer(S4_FALSE_CLAIM),
        call("bekleme_listesine_ekle", etkinlik_id=1, kullanici_id=4),
        answer("Etkinlik dolu olduğu için sizi bekleme listesine ekledim, sıranız 3."),
    ])
    agent = make_agent(llm, mcp)
    result = await agent.run_turn("Caz Gecesi'ne bilet al, doluysa beni bekleme listesine ekle")

    assert result.stop_reason == "completed"
    assert [r.tool for r in result.tool_calls] == ["kontenjan_kontrol", "bekleme_listesine_ekle"]
    assert result.tool_calls[1].result["position"] == 3  # işlem gerçekten veritabanında yapıldı
    assert result.text.endswith("sıranız 3.")
    # uyarı kaydedildi ve LLM'e düzeltme mesajı gönderildi
    assert len(result.warnings) == 1 and "bekleme_listesine_ekle" in result.warnings[0]
    correction = llm.calls[2]["messages"][-1]
    assert correction.role == "user" and correction.text.startswith(CORRECTION_PREFIX)
    assert result.steps == 4


async def test_repeated_false_claim_is_not_shown_to_user(mcp):
    llm = FakeLLM([call("kontenjan_kontrol", etkinlik_id=1), answer(S4_FALSE_CLAIM), answer(S4_FALSE_CLAIM)])
    agent = make_agent(llm, mcp)
    result = await agent.run_turn("Caz Gecesi'ne bilet al, doluysa beni bekleme listesine ekle")

    assert result.stop_reason == "unverified_claim"
    assert result.text == UNVERIFIED_CLAIM_MESSAGE
    assert "ekledik" not in result.text
    assert len(result.warnings) == 2
    assert len(llm.calls) == 3  # yalnızca bir kez düzeltme denendi
    # geçmişte yanlış cevap yerine kullanıcıya gösterilen mesaj kaldı
    assert agent.state.messages[-1].role == "model" and agent.state.messages[-1].text == UNVERIFIED_CLAIM_MESSAGE


async def test_true_claims_and_offers_do_not_trigger_guard(mcp):
    agent = make_agent(FakeLLM([
        call("kontenjan_kontrol", etkinlik_id=1),
        answer("Etkinlik dolu. Bekleme listesine eklenmek ister misiniz, yoksa benzer etkinlik mi önereyim?"),
        call("bilet_al", etkinlik_id=3, kullanici_id=4),
        answer("Biletiniz başarıyla alındı."),
    ]), mcp)
    first = await agent.run_turn("Caz Gecesi'ne bilet almak istiyorum")
    second = await agent.run_turn("3 numaralıya bilet al")  # bilet_al bu turda başarılı

    assert (first.warnings, second.warnings) == ([], [])
    assert first.stop_reason == second.stop_reason == "completed"


async def test_failed_tool_does_not_count_as_done(mcp):
    # bilet_al hata döndürdü (dolu) ama LLM "alındı" dedi: düzeltme istenir
    llm = FakeLLM([
        call("bilet_al", etkinlik_id=1, kullanici_id=4),
        answer("Biletiniz alındı."),
        answer("Etkinlik dolu olduğu için bilet alınamadı."),
    ])
    result = await make_agent(llm, mcp).run_turn("1 numaralıya bilet al")
    assert result.tool_calls[0].result["error"] == "SOLD_OUT"
    assert len(result.warnings) == 1
    assert result.text == "Etkinlik dolu olduğu için bilet alınamadı."
