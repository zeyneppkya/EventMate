"""EventMate MCP sunucusu.

Çalıştırma (stdio):
    python -m eventmate.mcp_server.server

Sunucu stdin/stdout üzerinden MCP protokolüyle konuşur; bu yüzden stdout'a
print() ile hiçbir şey yazılmamalıdır (loglar stderr'e gider).
"""

from mcp.server.mcpserver import MCPServer

from eventmate.mcp_server.tools.events import benzer_etkinlik_oner, etkinlik_ara, kontenjan_kontrol
from eventmate.mcp_server.tools.tickets import bilet_al
from eventmate.mcp_server.tools.waitlist import bekleme_listesine_ekle

mcp = MCPServer(name="EventMate")

# Araç adı = fonksiyon adı, açıklama = docstring, parametre şeması = tip ipuçları.
# Client list_tools() ile bu 5 aracı keşfeder.
for tool in (etkinlik_ara, kontenjan_kontrol, bilet_al, bekleme_listesine_ekle, benzer_etkinlik_oner):
    mcp.add_tool(tool)


def main() -> None:
    mcp.run()  # varsayılan transport: stdio


if __name__ == "__main__":
    main()
