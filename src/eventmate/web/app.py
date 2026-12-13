"""EventMate web arayüzü (demo için).

Agent mantığı burada yok: mevcut Agent (orchestrator) ve EventMateClient kullanılır.
Bu dosya yalnızca şunları yapar:
  - Sunucu açılırken MCP bağlantısını bir kez kurar (lifespan).
  - Kullanıcı mesajını Agent.run_turn'e verir.
  - Araç çağrılarını, "düşünüyor" ve Gemini bildirimlerini (tekrar deneme, yedek model)
    Server-Sent Events (SSE) ile tarayıcıya anında aktarır.

Uç noktalar:
  GET  /               tek HTML sayfası
  GET  /api/info       model, demo kullanıcıları, araçlar
  POST /api/new-chat   {"user_id"}: seçilen kullanıcıyla yeni sohbet
  POST /api/reset      veritabanını seed ile sıfırlar ve yeni sohbet başlatır
  POST /api/chat       {"message"}: cevap text/event-stream olarak akar
"""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from rich.errors import MarkupError
from rich.text import Text
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from eventmate.agent.orchestrator import Agent
from eventmate.database.seed import DEMO_USERS, seed
from eventmate.main import greeting, short_description, summarize_result
from eventmate.mcp_client.client import EventMateClient, ToolCallRecord

logger = logging.getLogger(__name__)

INDEX_HTML = Path(__file__).parent / "static" / "index.html"
BUSY_MESSAGE = "Önceki mesaj hâlâ işleniyor, lütfen bekleyin."


def plain_summary(result: dict[str, Any]) -> str:
    """Terminal arayüzündeki özet (main.summarize_result) renk kodlarından arındırılarak kullanılır."""
    summary = summarize_result(result)
    try:
        return Text.from_markup(summary).plain
    except MarkupError:
        return summary


class ObservedLLM:
    """LLM'i saran ince katman: her LLM çağrısından önce 'düşünüyor' olayı yayınlar.

    Agent bu nesneyi normal LLM gibi kullanır (aynı generate arayüzü); karar mantığı değişmez.
    """

    def __init__(self, llm: Any, on_generate) -> None:
        self._llm = llm
        self._on_generate = on_generate

    @property
    def model(self) -> str:
        return getattr(self._llm, "model", "?")

    async def generate(self, system_prompt, messages, tools):
        self._on_generate()
        return await self._llm.generate(system_prompt, messages, tools)


class WebSession:
    """Sunucudaki tek demo oturumu: MCP bağlantısı, seçili kullanıcı ve onun Agent'ı."""

    def __init__(self, llm: Any, db_path: Path | None = None) -> None:
        self.llm = llm
        self.observed_llm = ObservedLLM(llm, self._on_generate)
        self.db_path = db_path  # None: seed, MCP sunucusuyla aynı yolu kullanır (.env DB_PATH veya varsayılan)
        self.mcp: EventMateClient | None = None
        self.agent: Agent | None = None
        self.user: dict[str, Any] = DEMO_USERS[0]
        self.tools: list[dict[str, Any]] = []
        self.busy = False  # aynı anda tek mesaj işlenir
        self._queue: asyncio.Queue | None = None  # işlenen mesajın olay kuyruğu (SSE akışı)
        self._tool_index = 0
        # GeminiLLM tekrar deneme / yedek model bildirimlerini on_event ile verir: tarayıcıya aktar
        if hasattr(llm, "on_event"):
            llm.on_event = self._on_llm_event

    # --- Olaylar (SSE kuyruğuna) ---

    def _emit(self, event: str, data: dict[str, Any]) -> None:
        if self._queue is not None:
            self._queue.put_nowait((event, data))

    def _on_generate(self) -> None:
        step = self.agent.state.step_count if self.agent else 0
        self._emit("thinking", {"step": step, "model": self.observed_llm.model})

    def _on_llm_event(self, message: str) -> None:
        self._emit("warning", {"message": message})

    def _on_tool_call(self, record: ToolCallRecord) -> None:
        self._tool_index += 1
        self._emit("tool", {
            "index": self._tool_index,
            "tool": record.tool,
            "arguments": record.arguments,
            "success": record.success,
            "error": record.result.get("error"),
            "summary": plain_summary(record.result),
            "duration_ms": record.duration_ms,
        })

    # --- Oturum işlemleri ---

    async def new_chat(self, user_id: int | None = None) -> None:
        """Yeni Agent = boş konuşma geçmişi. Araçlar MCP'den keşfedilir (tool discovery)."""
        if user_id is not None:
            self.user = next(u for u in DEMO_USERS if u["user_id"] == user_id)
        self.agent = Agent(self.observed_llm, self.mcp, user_id=self.user["user_id"], user_name=self.user["name"])
        self.tools = await self.agent.start()

    async def reset_database(self) -> None:
        await asyncio.to_thread(seed, self.db_path)
        await self.new_chat()

    async def run_turn(self, text: str, queue: asyncio.Queue) -> None:
        """Mesajı Agent'a verir; olaylar kuyruğa yazılır, sonunda None ile akış kapanır."""
        self._queue = queue
        self._tool_index = 0
        try:
            result = await self.agent.run_turn(text, on_tool_call=self._on_tool_call)
            for warning in result.warnings:  # güvenlik kontrolü uyarıları
                self._emit("warning", {"message": warning})
            self._emit("answer", {
                "text": result.text,
                "steps": result.steps,
                "tool_calls": len(result.tool_calls),
                "model": self.observed_llm.model,
                "stop_reason": result.stop_reason,
            })
        except Exception as exc:  # beklenmeyen hata sayfayı kilitlemesin
            logger.exception("Mesaj işlenirken hata")
            self._emit("error", {"message": f"Beklenmeyen bir hata oluştu: {exc}"})
        finally:
            self._queue = None
            self.busy = False
            queue.put_nowait(None)

    def info(self) -> dict[str, Any]:
        models = getattr(self.llm, "models", [self.observed_llm.model])
        return {
            "model": self.observed_llm.model,
            "fallbacks": models[1:],
            "users": [{"user_id": u["user_id"], "name": u["name"]} for u in DEMO_USERS],
            "user_id": self.user["user_id"],
            "greeting": greeting(self.user["name"]),
            # sağ paneldeki başlangıç kartı için: sunucudan keşfedilen araçlar ve kısa açıklamaları
            "tools": [{"name": t["name"], "description": short_description(t["description"])} for t in self.tools],
        }


async def _sse(queue: asyncio.Queue):
    """Kuyruktaki olayları SSE biçiminde gönderir: 'event: ad' + 'data: json'."""
    while (item := await queue.get()) is not None:
        event, data = item
        yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def create_app(llm: Any, db_path: Path | None = None, mcp_env: dict[str, str] | None = None) -> Starlette:
    """Web uygulamasını oluşturur. Testlerde sahte LLM ve geçici veritabanı verilir."""
    session = WebSession(llm, db_path)

    @asynccontextmanager
    async def lifespan(app: Starlette):
        # MCP sunucusu (alt süreç) web sunucusu açılırken bir kez başlatılır, kapanırken kapatılır
        async with EventMateClient(env=mcp_env) as mcp:
            session.mcp = mcp
            await session.new_chat()
            yield

    async def index(request: Request):
        return FileResponse(INDEX_HTML, media_type="text/html; charset=utf-8")

    async def info(request: Request):
        return JSONResponse(session.info())

    async def new_chat(request: Request):
        if session.busy:
            return JSONResponse({"error": BUSY_MESSAGE}, status_code=409)
        body = await request.json()
        user_id = body.get("user_id", session.user["user_id"])
        if user_id not in {u["user_id"] for u in DEMO_USERS}:
            return JSONResponse({"error": "Geçersiz kullanıcı."}, status_code=400)
        await session.new_chat(user_id)
        return JSONResponse(session.info())

    async def reset(request: Request):
        if session.busy:
            return JSONResponse({"error": BUSY_MESSAGE}, status_code=409)
        await session.reset_database()
        return JSONResponse({"message": "Veritabanı sıfırlandı, yeni sohbet başladı.", **session.info()})

    async def chat(request: Request):
        body = await request.json()
        text = str(body.get("message", "")).strip()
        if not text:
            return JSONResponse({"error": "Mesaj boş olamaz."}, status_code=400)
        if session.busy:
            return JSONResponse({"error": BUSY_MESSAGE}, status_code=409)
        session.busy = True
        queue: asyncio.Queue = asyncio.Queue()
        # Tur, istekten bağımsız bir görev olarak çalışır; tarayıcı bağlantısı kopsa da yarıda kesilmez
        asyncio.create_task(session.run_turn(text, queue))
        return StreamingResponse(
            _sse(queue),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    app = Starlette(
        routes=[
            Route("/", index),
            Route("/api/info", info),
            Route("/api/new-chat", new_chat, methods=["POST"]),
            Route("/api/reset", reset, methods=["POST"]),
            Route("/api/chat", chat, methods=["POST"]),
        ],
        lifespan=lifespan,
    )
    app.state.session = session
    return app
