"""EventMate MCP sunucusu.

Çalıştırma (stdio):
    python -m eventmate.mcp_server.server

Sunucu stdin/stdout üzerinden MCP protokolüyle konuşur; bu yüzden stdout'a
print() ile hiçbir şey yazılmamalıdır (loglar stderr'e gider).
"""

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from eventmate.mcp_server.tools.events import benzer_etkinlik_oner, etkinlik_ara, kontenjan_kontrol
from eventmate.mcp_server.tools.tickets import bilet_al
from eventmate.mcp_server.tools.waitlist import bekleme_listesine_ekle

mcp = MCPServer(name="EventMate")

# Salt okunur araçlar: veritabanını değiştirmez, aynı çağrı aynı sonucu verir.
READ_ONLY = dict(read_only_hint=True, idempotent_hint=True, open_world_hint=False)

# Araç adı = fonksiyon adı, açıklama = docstring, parametre şeması = tip ipuçları.
# ToolAnnotations istemciye aracın veri değiştirip değiştirmediğini bildiren ipuçlarıdır.
mcp.add_tool(etkinlik_ara, annotations=ToolAnnotations(title="Etkinlik ara", **READ_ONLY))
mcp.add_tool(kontenjan_kontrol, annotations=ToolAnnotations(title="Kontenjan kontrol", **READ_ONLY))
mcp.add_tool(benzer_etkinlik_oner, annotations=ToolAnnotations(title="Benzer etkinlik öner", **READ_ONLY))
mcp.add_tool(
    bilet_al,
    annotations=ToolAnnotations(
        title="Bilet al",
        read_only_hint=False,
        destructive_hint=True,  # geri alınamaz; ayrıca kullanıcıyı bekleme listesinden siler
        idempotent_hint=False,  # her başarılı çağrı yeni bir bilet oluşturur
        open_world_hint=False,
    ),
)
mcp.add_tool(
    bekleme_listesine_ekle,
    annotations=ToolAnnotations(
        title="Bekleme listesine ekle",
        read_only_hint=False,
        destructive_hint=False,  # yalnızca kayıt ekler
        idempotent_hint=True,  # tekrar çağrılırsa yeni kayıt açılmaz (ALREADY_IN_WAITING_LIST)
        open_world_hint=False,
    ),
)


def main() -> None:
    mcp.run()  # varsayılan transport: stdio


if __name__ == "__main__":
    main()
