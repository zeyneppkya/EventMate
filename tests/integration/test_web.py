"""Web arayüzü uç noktaları testi.

LLM sahtedir (gerçek Gemini çağrılmaz); MCP sunucusu gerçek alt süreç olarak geçici
veritabanıyla çalışır. Starlette TestClient, sunucunun lifespan'ını (MCP bağlantısı) da çalıştırır.
"""

import json

import pytest
from starlette.testclient import TestClient

from eventmate.agent.llm import LLMResponse
from eventmate.agent.state import ToolCall
from eventmate.web.app import create_app


def call(name: str, **arguments) -> LLMResponse:
    return LLMResponse(text=None, tool_calls=[ToolCall(name, arguments, id=f"id-{name}")])


def answer(text: str) -> LLMResponse:
    return LLMResponse(text=text)


class FakeLLM:
    """Sırayla cevap döndüren sahte LLM. GeminiLLM gibi model, models ve on_event alanları var."""

    def __init__(self, responses, notices=None):
        self.responses = list(responses)
        self.notices = list(notices or [])  # generate sırasında on_event ile verilecek bildirimler
        self.model = "sahte-model"
        self.models = ["sahte-model", "sahte-yedek"]
        self.on_event = None

    async def generate(self, system_prompt, messages, tools):
        if self.notices and self.on_event:
            self.on_event(self.notices.pop(0))
        return self.responses.pop(0)


def read_events(response) -> list[tuple[str, dict]]:
    """SSE gövdesini (event, data) listesine çevirir."""
    events = []
    for chunk in response.text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in chunk.split("\n"))
        events.append((lines["event"], json.loads(lines["data"])))
    return events


@pytest.fixture
def make_client(db_path):
    clients = []

    def factory(llm):
        client = TestClient(create_app(llm, db_path=db_path, mcp_env={"DB_PATH": str(db_path)}))
        client.__enter__()  # lifespan: MCP bağlantısı kurulur
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.__exit__(None, None, None)


def test_page_opens(make_client):
    client = make_client(FakeLLM([]))
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    page = response.text
    for text in ("EventMate", "Yeni sohbet", "Veritabanını sıfırla", "Agent'ın adımları", "Demo kullanıcısı",
                 "MCP sunucusundan keşfedilen araçlar"):
        assert text in page
    assert "http://" not in page and "https://" not in page  # internetten kütüphane yüklenmiyor


def test_info_lists_model_users_and_discovered_tools(make_client):
    info = make_client(FakeLLM([])).get("/api/info").json()
    assert info["model"] == "sahte-model"
    assert info["fallbacks"] == ["sahte-yedek"]
    assert [u["user_id"] for u in info["users"]] == [1, 2, 3, 4, 5]
    assert info["user_id"] == 1
    # karşılama sade Türkçe, araç adı yok
    assert info["greeting"] == "Merhaba Ayşe! Etkinlik bulma ve bilet alma konusunda yardımcı olabilirim."
    # başlangıç kartı için araçlar sunucudan, adı ve kısa açıklamasıyla geliyor
    tools = {t["name"]: t["description"] for t in info["tools"]}
    assert set(tools) == {"etkinlik_ara", "kontenjan_kontrol", "bilet_al", "bekleme_listesine_ekle", "benzer_etkinlik_oner"}
    assert tools["bilet_al"] == "Kullanıcı adına bir etkinliğe 1 adet bilet satın alır ve bilet kodunu döndürür."
    assert all("\n" not in d and d for d in tools.values())


def test_chat_streams_tool_steps_and_answer(make_client):
    llm = FakeLLM(
        [call("kontenjan_kontrol", etkinlik_id=1),
         call("bekleme_listesine_ekle", etkinlik_id=1, kullanici_id=1),
         answer("Etkinlik dolu, sizi bekleme listesine ekledim (sıra 3).")],
        notices=["Gemini (sahte-model) 503 hatası verdi; tekrar deneniyor (2/2)..."],
    )
    client = make_client(llm)
    response = client.post("/api/chat", json={"message": "Caz Gecesi'ne bilet al, doluysa bekleme listesine ekle"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = read_events(response)
    assert [e for e, _ in events] == ["thinking", "warning", "tool", "thinking", "tool", "thinking", "answer"]

    data = [d for _, d in events]
    assert data[0] == {"step": 1, "model": "sahte-model"}
    assert "tekrar deneniyor" in data[1]["message"]  # Gemini bildirimi anında geldi
    assert data[2]["index"] == 1 and data[2]["tool"] == "kontenjan_kontrol" and data[2]["success"] is True
    assert data[2]["arguments"] == {"etkinlik_id": 1}
    assert "kalan yer 0 / 300" in data[2]["summary"] and "[" not in data[2]["summary"]  # renk kodu yok
    assert data[4]["tool"] == "bekleme_listesine_ekle" and "sıra: 3" in data[4]["summary"]
    assert data[6] == {"text": "Etkinlik dolu, sizi bekleme listesine ekledim (sıra 3).", "steps": 3,
                       "tool_calls": 2, "model": "sahte-model", "stop_reason": "completed"}


def test_failed_tool_and_guard_warning_are_streamed(make_client):
    llm = FakeLLM([
        call("bilet_al", etkinlik_id=999, kullanici_id=1),
        answer("Biletiniz alındı."),  # yanlış iddia: güvenlik kontrolü düzeltme ister
        answer("Bu numarada bir etkinlik bulamadım."),
    ])
    events = read_events(make_client(llm).post("/api/chat", json={"message": "999'a bilet al"}))
    tool = next(d for e, d in events if e == "tool")
    assert tool["success"] is False and tool["error"] == "EVENT_NOT_FOUND"
    warnings = [d["message"] for e, d in events if e == "warning"]
    assert any(w.startswith("Güvenlik kontrolü") for w in warnings)
    assert events[-1][1]["text"] == "Bu numarada bir etkinlik bulamadım."


def test_history_new_chat_and_user_change(make_client):
    llm = FakeLLM([answer("Merhaba!"), answer("Tekrar merhaba!"), answer("Selam Can!")])
    client = make_client(llm)
    client.post("/api/chat", json={"message": "selam"})
    client.post("/api/chat", json={"message": "nasılsın"})
    session = client.app.state.session
    assert [m.role for m in session.agent.state.messages] == ["user", "model", "user", "model"]  # geçmiş korunuyor

    info = client.post("/api/new-chat", json={"user_id": 4}).json()
    assert info["user_id"] == 4
    assert info["greeting"].startswith("Merhaba Can!") and len(info["tools"]) == 5  # yeni sohbette de araç kartı
    assert session.agent.state.messages == [] and session.agent.state.user_name == "Can Öztürk"
    client.post("/api/chat", json={"message": "selam"})
    assert session.agent.state.user_id == 4

    assert client.post("/api/new-chat", json={"user_id": 99}).status_code == 400


def test_reset_restores_database(make_client):
    llm = FakeLLM([
        call("bilet_al", etkinlik_id=3, kullanici_id=1), answer("Biletiniz alındı."),
        call("bilet_al", etkinlik_id=3, kullanici_id=1), answer("Zaten biletiniz var."),
        call("bilet_al", etkinlik_id=3, kullanici_id=1), answer("Biletiniz alındı."),
    ])
    client = make_client(llm)

    def buy():
        events = read_events(client.post("/api/chat", json={"message": "3'e bilet al"}))
        return next(d for e, d in events if e == "tool")

    assert buy()["success"] is True
    assert buy()["error"] == "ALREADY_HAS_TICKET"  # veritabanında bilet var

    response = client.post("/api/reset")
    assert response.status_code == 200
    assert "sıfırlandı" in response.json()["message"]
    assert len(response.json()["tools"]) == 5
    assert client.app.state.session.agent.state.messages == []  # yeni sohbet başladı
    assert buy()["success"] is True  # seed sonrası bilet yok, tekrar alınabiliyor


def test_rejects_empty_message_and_parallel_requests(make_client):
    client = make_client(FakeLLM([]))
    assert client.post("/api/chat", json={"message": "  "}).status_code == 400
    client.app.state.session.busy = True  # bir mesaj işleniyormuş gibi
    for url, body in (("/api/chat", {"message": "x"}), ("/api/reset", {}), ("/api/new-chat", {"user_id": 2})):
        response = client.post(url, json=body)
        assert response.status_code == 409 and "işleniyor" in response.json()["error"]
