"""Gemini bağdaştırıcısı testleri. Gerçek API çağrılmaz; SDK'nın ağ katmanı sahtesiyle değiştirilir."""

import asyncio
import time
from types import SimpleNamespace

import httpx2
import pytest
from google.genai import errors, types

from eventmate.agent.llm import (
    GeminiLLM,
    LLMError,
    build_gemini_tool,
    parse_response,
    to_gemini_contents,
    to_gemini_schema,
)
from eventmate.agent.state import Message, ToolCall, ToolResult
from eventmate.mcp_client.client import _strip_titles
from eventmate.mcp_server.server import mcp


def _real_mcp_tools() -> list[dict]:
    """Sunucudaki gerçek araç şemaları (client.list_tools() ile aynı biçim), süreç içinden."""
    tools = asyncio.run(mcp.list_tools())
    return [{"name": t.name, "description": t.description, "parameters": _strip_titles(t.input_schema)} for t in tools]


# --- Şema dönüşümü ---

def test_any_of_null_becomes_nullable():
    schema = {
        "anyOf": [{"type": "string"}, {"type": "null"}],
        "default": None,
        "description": "Şehir adı",
    }
    assert to_gemini_schema(schema) == {"type": "string", "nullable": True, "description": "Şehir adı"}


def test_type_list_and_default_and_unknown_keys():
    schema = {"type": ["integer", "null"], "default": 10, "description": "Limit", "title": "X", "additionalProperties": False}
    assert to_gemini_schema(schema) == {"type": "integer", "nullable": True, "description": "Limit (Varsayılan: 10)"}


def test_nested_object_schema():
    schema = {
        "type": "object",
        "properties": {"a": {"anyOf": [{"type": "number"}, {"type": "null"}]}, "b": {"type": "boolean", "default": False}},
        "required": ["b"],
    }
    result = to_gemini_schema(schema)
    assert result["properties"]["a"] == {"type": "number", "nullable": True}
    assert result["properties"]["b"] == {"type": "boolean", "description": "(Varsayılan: False)"}
    assert result["required"] == ["b"]


def test_real_tool_schemas_convert_without_any_of():
    tools = _real_mcp_tools()
    gemini_tool = build_gemini_tool(tools)
    names = {d.name for d in gemini_tool.function_declarations}
    assert names == {"etkinlik_ara", "kontenjan_kontrol", "bilet_al", "bekleme_listesine_ekle", "benzer_etkinlik_oner"}

    search = next(d for d in gemini_tool.function_declarations if d.name == "etkinlik_ara")
    kategori = search.parameters.properties["kategori"]
    assert kategori.type == types.Type.STRING and kategori.nullable is True
    assert kategori.any_of is None
    assert "Atölyeler" in search.description


# --- Geçmiş ve cevap dönüşümü ---

def test_history_to_gemini_contents():
    messages = [
        Message(role="user", text="Ankara'da konser var mı?"),
        Message(role="model", tool_calls=[ToolCall("etkinlik_ara", {"sehir": "Ankara"}, id="c1")]),
        Message(role="tool", tool_results=[ToolResult("etkinlik_ara", {"success": True, "count": 0}, id="c1")]),
    ]
    contents = to_gemini_contents(messages)
    assert [c.role for c in contents] == ["user", "model", "user"]
    assert contents[1].parts[0].function_call.name == "etkinlik_ara"
    response = contents[2].parts[0].function_response
    assert response.name == "etkinlik_ara" and response.id == "c1" and response.response["count"] == 0


def test_model_raw_content_is_sent_back_unchanged():
    raw = types.Content(role="model", parts=[types.Part(text="x", thought_signature=b"imza")])
    contents = to_gemini_contents([Message(role="model", text="x", raw=raw)])
    assert contents[0] is raw


def _response(*parts: types.Part) -> types.GenerateContentResponse:
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)))]
    )


def test_parse_response_with_tool_call_and_thought():
    response = _response(
        types.Part(text="iç düşünce", thought=True),
        types.Part(function_call=types.FunctionCall(name="kontenjan_kontrol", args={"etkinlik_id": 1}, id="x")),
    )
    parsed = parse_response(response)
    assert parsed.text is None  # thought metni kullanıcıya gösterilmez
    assert parsed.tool_calls == [ToolCall("kontenjan_kontrol", {"etkinlik_id": 1}, id="x")]
    assert parsed.raw is response.candidates[0].content


def test_parse_response_text_only():
    parsed = parse_response(_response(types.Part(text="Merhaba!")))
    assert parsed.text == "Merhaba!" and parsed.tool_calls == []


# --- Tekrar deneme, zaman aşımı ve yedek modele geçiş (gerçek API çağrılmaz) ---

HANG = "HANG"  # sahte Gemini'nin hiç cevap vermemesi


class FakeModels:
    """client.aio.models.generate_content yerine geçer.

    outcomes: model adı -> sırayla dönecek sonuçlar (Exception, HANG veya cevap).
    Her çağrının hangi modele yapıldığı self.calls listesine yazılır.
    """

    def __init__(self, outcomes: dict[str, list]):
        self.outcomes = {model: list(items) for model, items in outcomes.items()}
        self.calls: list[str] = []

    async def generate_content(self, *, model, contents, config):
        self.calls.append(model)
        outcome = self.outcomes[model].pop(0)
        if outcome is HANG:
            await asyncio.sleep(60)  # takılan istek: zaman sınırı bunu kesmeli
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _llm_with(outcomes: dict[str, list], fallbacks=(), max_retries=1, timeout=0.2):
    events: list[str] = []
    llm = GeminiLLM(
        api_key="test-key",
        model="ana",
        fallback_models=list(fallbacks),
        timeout_seconds=timeout,
        max_retries=max_retries,
        retry_delay=0,
        on_event=events.append,
    )
    fake = FakeModels(outcomes)
    # gerçek genai istemcisi yerine yalnızca aio.models.generate_content'i olan sahte nesne
    llm._client = SimpleNamespace(aio=SimpleNamespace(models=fake))
    return llm, fake, events


def _api_error(code: int) -> errors.APIError:
    cls = errors.ClientError if code < 500 else errors.ServerError
    return cls(code, {"error": {"code": code, "message": "test", "status": "TEST"}})


def _ok(text="tamam"):
    return _response(types.Part(text=text))


def _generate(llm):
    return asyncio.run(llm.generate("sistem", [Message(role="user", text="selam")], []))


# Tekrar deneme (tek model)

def test_retries_on_quota_error_then_succeeds():
    llm, fake, events = _llm_with({"ana": [_api_error(429), _ok()]})
    assert _generate(llm).text == "tamam"
    assert fake.calls == ["ana", "ana"]
    assert "429" in events[0] and "tekrar deneniyor (2/2)" in events[0]


def test_retries_on_network_and_server_errors():
    llm, fake, _ = _llm_with({"ana": [httpx2.ConnectError("yok"), _api_error(503), _ok("ok")]}, max_retries=2)
    assert _generate(llm).text == "ok"
    assert len(fake.calls) == 3


def test_non_retryable_error_is_not_retried_and_no_fallback():
    llm, fake, _ = _llm_with({"ana": [_api_error(404)], "yedek": [_ok()]}, fallbacks=["yedek"])
    with pytest.raises(LLMError) as exc_info:
        _generate(llm)
    assert fake.calls == ["ana"]
    assert "LLM_MODEL" in exc_info.value.user_message


# Zaman aşımı

def test_timeout_is_retried():
    llm, fake, events = _llm_with({"ana": [HANG, _ok()]})
    assert _generate(llm).text == "tamam"
    assert fake.calls == ["ana", "ana"]
    assert "0.2 saniye içinde yanıt vermedi" in events[0]


def test_timeout_does_not_hang():
    """Hiç cevap vermeyen Gemini'de çağrı en geç (deneme sayısı x zaman sınırı) içinde biter."""
    llm, fake, _ = _llm_with({"ana": [HANG, HANG]})
    started = time.perf_counter()
    with pytest.raises(LLMError) as exc_info:
        _generate(llm)
    assert time.perf_counter() - started < 2
    assert "yanıt vermedi" in exc_info.value.user_message
    assert fake.calls == ["ana", "ana"]


# Yedek modele geçiş

def test_timeout_falls_back_to_next_model():
    llm, fake, events = _llm_with({"ana": [HANG, HANG], "yedek1": [_ok("yedekten")]}, fallbacks=["yedek1", "yedek2"])
    assert _generate(llm).text == "yedekten"
    assert fake.calls == ["ana", "ana", "yedek1"]
    assert any("Yedek modele geçiliyor: yedek1" in e for e in events)
    assert llm.model == "yedek1"


def test_server_and_quota_errors_fall_back_through_the_list():
    llm, fake, events = _llm_with(
        {"ana": [_api_error(503), _api_error(503)], "yedek1": [_api_error(429), _api_error(429)], "yedek2": [_ok("son")]},
        fallbacks=["yedek1", "yedek2"],
    )
    assert _generate(llm).text == "son"
    assert fake.calls == ["ana", "ana", "yedek1", "yedek1", "yedek2"]
    switches = [e for e in events if "Yedek modele geçiliyor" in e]
    assert len(switches) == 2 and switches[1].endswith("yedek2")


def test_fallback_model_is_kept_for_next_requests():
    llm, fake, _ = _llm_with({"ana": [_api_error(503), _api_error(503)], "yedek": [_ok("1"), _ok("2")]}, fallbacks=["yedek"])
    _generate(llm)
    assert _generate(llm).text == "2"
    assert fake.calls == ["ana", "ana", "yedek", "yedek"]  # ikinci istek doğrudan yedeğe gitti


def test_all_models_fail():
    llm, fake, _ = _llm_with({"ana": [HANG, HANG], "yedek": [_api_error(503), _api_error(503)]}, fallbacks=["yedek"])
    with pytest.raises(LLMError) as exc_info:
        _generate(llm)
    assert fake.calls == ["ana", "ana", "yedek", "yedek"]
    assert "Yedek modeller de denendi" in exc_info.value.user_message


# .env ayarları (gerçek .env okunmaz)

@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr("eventmate.agent.llm.load_dotenv", lambda *a, **k: None)
    for key in ("LLM_API_KEY", "LLM_MODEL", "LLM_FALLBACK_MODELS", "LLM_TIMEOUT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    return monkeypatch


def test_from_env_reads_models_and_timeout(env):
    env.setenv("LLM_MODEL", "m1")
    env.setenv("LLM_FALLBACK_MODELS", " m2, m3 ,,m1")
    env.setenv("LLM_TIMEOUT", "12.5")
    llm = GeminiLLM.from_env()
    assert llm.models == ["m1", "m2", "m3"]  # boşluklar ve tekrarlar temizlendi
    assert llm.timeout_seconds == 12.5


def test_from_env_defaults(env):
    # .env'de tanımlı değilse .env.example'daki değerler kullanılır
    llm = GeminiLLM.from_env()
    assert llm.models == ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.6-flash"]
    assert llm.timeout_seconds == 15


def test_from_env_empty_values_use_defaults(env):
    env.setenv("LLM_MODEL", "")
    env.setenv("LLM_FALLBACK_MODELS", "")
    env.setenv("LLM_TIMEOUT", "")
    llm = GeminiLLM.from_env()
    assert llm.models == ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.6-flash"]
    assert llm.timeout_seconds == 15


@pytest.mark.parametrize("value", ["abc", "0", "-5"])
def test_from_env_invalid_timeout(env, value):
    env.setenv("LLM_TIMEOUT", value)
    with pytest.raises(LLMError) as exc_info:
        GeminiLLM.from_env()
    assert "LLM_TIMEOUT" in exc_info.value.user_message
