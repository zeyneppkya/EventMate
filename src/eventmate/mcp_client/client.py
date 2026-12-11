"""EventMate MCP istemcisi.

Sunucuyu stdio ile alt süreç olarak başlatır ve MCP protokolü üzerinden konuşur.
Agent araçları doğrudan fonksiyon çağrısıyla değil, bu istemci üzerinden kullanır.

Deneme (LLM yok):
    python -m eventmate.mcp_client.client
"""

import asyncio
import json
import sys
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from mcp import Client, MCPError, StdioServerParameters
from mcp_types import CONNECTION_CLOSED, REQUEST_TIMEOUT

from eventmate.database.connection import PROJECT_ROOT, error_result

DEFAULT_SERVER_ARGS = ["-m", "eventmate.mcp_server.server"]


@dataclass
class ToolCallRecord:
    """Bir araç çağrısının kaydı: demoda ve testlerde 'hangi araç çağrıldı' göstermek için."""

    tool: str
    arguments: dict[str, Any]
    result: dict[str, Any]
    duration_ms: float
    started_at: str = field(default_factory=lambda: datetime.now().strftime("%H:%M:%S"))

    @property
    def success(self) -> bool:
        return bool(self.result.get("success"))


def _strip_titles(schema: Any) -> Any:
    """Pydantic'in eklediği 'title' alanlarını şemadan temizler (LLM için gereksiz gürültü).

    Yalnızca şema anahtar kelimesi olan 'title' silinir; 'properties' altındaki
    parametre adları (ör. bir parametrenin adı 'title' olsa bile) korunur.
    """
    if isinstance(schema, dict):
        cleaned = {}
        for key, value in schema.items():
            if key == "title":
                continue
            if key == "properties" and isinstance(value, dict):
                cleaned[key] = {name: _strip_titles(sub) for name, sub in value.items()}
            else:
                cleaned[key] = _strip_titles(value)
        return cleaned
    if isinstance(schema, list):
        return [_strip_titles(item) for item in schema]
    return schema


class EventMateClient:
    """MCP sunucusuna bağlanan istemci. 'async with' ile kullanılır.

        async with EventMateClient() as client:
            tools = await client.list_tools()
            result = await client.call_tool("kontenjan_kontrol", {"etkinlik_id": 1})
    """

    def __init__(
        self,
        command: str | None = None,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        # Varsayılan: bu Python yorumlayıcısıyla "python -m eventmate.mcp_server.server"
        self._params = StdioServerParameters(
            command=command or sys.executable,
            args=args if args is not None else DEFAULT_SERVER_ARGS,
            env=env,  # ek ortam değişkenleri (ör. testlerde DB_PATH)
            cwd=str(PROJECT_ROOT),
        )
        self.timeout_seconds = timeout_seconds
        self.call_log: list[ToolCallRecord] = []  # tüm araç çağrıları sırayla burada
        self._client: Client | None = None
        self._stack: AsyncExitStack | None = None
        self._tool_names: set[str] | None = None  # sunucudan keşfedilen araç adları

    # --- Bağlantı (async context manager) ---

    async def __aenter__(self) -> "EventMateClient":
        # AsyncExitStack: çıkışta SDK Client'ı ve alt süreci düzgünce kapatır
        self._stack = AsyncExitStack()
        try:
            self._client = await self._stack.enter_async_context(
                Client(self._params, read_timeout_seconds=self.timeout_seconds)
            )
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, *exc_info) -> None:
        if self._stack is not None:
            await self._stack.aclose()
        self._client = None
        self._stack = None

    def _require_client(self) -> Client:
        if self._client is None:
            raise RuntimeError("EventMateClient 'async with' bloğu içinde kullanılmalı.")
        return self._client

    # --- Tool Discovery ---

    async def list_tools(self) -> list[dict[str, Any]]:
        """Araçları MCP üzerinden keşfeder: [{"name", "description", "parameters"}, ...].

        Liste kodda sabit değildir; her çağrıda sunucudan (tools/list) alınır.
        'parameters' aracın JSON Schema biçimindeki girdi şemasıdır.
        """
        result = await self._require_client().list_tools()
        tools = [
            {
                "name": tool.name,
                "description": tool.description or "",
                "parameters": _strip_titles(tool.input_schema),
            }
            for tool in result.tools
        ]
        self._tool_names = {t["name"] for t in tools}
        return tools

    # --- Araç çağırma ---

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Aracı MCP üzerinden çağırır ve sonucu dict olarak döndürür.

        Hiçbir durumda exception fırlatmaz; sorun olursa
        {"success": False, "error": KOD, "message": ...} döner. Her çağrı call_log'a eklenir.
        """
        arguments = dict(arguments or {})
        started = time.perf_counter()
        result = await self._call(name, arguments)
        duration_ms = round((time.perf_counter() - started) * 1000, 1)
        self.call_log.append(ToolCallRecord(name, arguments, result, duration_ms))
        return result

    async def _call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        client = self._require_client()
        try:
            # Araç listesi henüz alınmadıysa önce sunucudan keşfet
            if self._tool_names is None:
                await self.list_tools()
            if name not in self._tool_names:
                return error_result(
                    "UNKNOWN_TOOL",
                    f"'{name}' adında bir araç yok. Mevcut araçlar: {', '.join(sorted(self._tool_names))}.",
                )

            response = await client.call_tool(name, arguments, read_timeout_seconds=self.timeout_seconds)
        except MCPError as exc:
            if exc.code == REQUEST_TIMEOUT:
                return error_result(
                    "TIMEOUT", f"'{name}' aracı {self.timeout_seconds:g} saniye içinde yanıt vermedi."
                )
            if exc.code == CONNECTION_CLOSED:
                return error_result("SERVER_UNAVAILABLE", "MCP sunucusuyla bağlantı koptu (sunucu kapanmış olabilir).")
            return error_result("MCP_ERROR", f"MCP hatası ({exc.code}): {exc.message}")
        except Exception as exc:  # bağlantı/akış hataları: sunucu çökmüş olabilir
            return error_result("SERVER_UNAVAILABLE", f"MCP sunucusuna ulaşılamadı: {type(exc).__name__}: {exc}")

        # Araç hiç çalıştırılamadıysa (ör. SDK şemaya uymayan parametreyi reddetti) is_error=true gelir
        text = "\n".join(getattr(c, "text", "") for c in response.content).strip()
        if response.is_error:
            return error_result("TOOL_REJECTED", text or f"'{name}' aracı çağrıyı reddetti.")

        # Araçlarımız dict döndürür; SDK bunu structured_content olarak taşır
        if isinstance(response.structured_content, dict):
            return response.structured_content
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
        return {"success": True, "text": text}


# --- Deneme: python -m eventmate.mcp_client.client ---

def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


async def _demo() -> None:
    async with EventMateClient() as client:
        print("=== Sunucudan keşfedilen araçlar (tools/list) ===")
        for tool in await client.list_tools():
            params = ", ".join(
                f"{name}{'' if name in tool['parameters'].get('required', []) else '?'}"
                for name in tool["parameters"].get("properties", {})
            )
            print(f"- {tool['name']}({params})")
            print(f"    {tool['description'].splitlines()[0]}")

        print("\n=== etkinlik_ara: İstanbul'daki konserler ===")
        search = await client.call_tool(
            "etkinlik_ara", {"kategori": "Konser ve müzik etkinlikleri", "sehir": "İstanbul"}
        )
        if search.get("success"):
            for e in search["events"]:
                print(
                    f"  [{e['event_id']}] {e['title']} | {e['event_date']} | {e['venue']} | "
                    f"{e['price']:g} TL | kalan: {e['remaining']}"
                )
        else:
            _print_json(search)

        print("\n=== kontenjan_kontrol: etkinlik 1 ===")
        _print_json(await client.call_tool("kontenjan_kontrol", {"etkinlik_id": 1}))

        print("\n=== Çağrı kaydı ===")
        for i, rec in enumerate(client.call_log, start=1):
            status = "OK" if rec.success else f"HATA ({rec.result.get('error')})"
            args = json.dumps(rec.arguments, ensure_ascii=False)
            print(f"  {i}. {rec.started_at} {rec.tool}({args}) -> {status}, {rec.duration_ms} ms")


if __name__ == "__main__":
    asyncio.run(_demo())
