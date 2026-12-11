"""Yalnızca client testleri için sahte MCP sunucusu.

Zaman aşımı ve sunucu çökmesi gerçek sunucuda kolayca oluşturulamadığı için
bu durumları bilerek üreten iki araç içerir. Testler bunu dosya yolu ile başlatır.
"""

import asyncio
import os

from mcp.server.mcpserver import MCPServer

mcp = MCPServer(name="FakeServer")


async def yavas_arac(saniye: float = 10) -> dict:
    """Verilen süre kadar bekler (zaman aşımı testi için)."""
    await asyncio.sleep(saniye)
    return {"success": True}


def cokert() -> dict:
    """Sunucu sürecini aniden sonlandırır (çökme testi için)."""
    os._exit(1)


mcp.add_tool(yavas_arac)
mcp.add_tool(cokert)

if __name__ == "__main__":
    mcp.run()
