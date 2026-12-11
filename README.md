# EventMate

MCP (Model Context Protocol) tabanlı, etkinlik arama ve bilet alma asistanı.
BYM452 Doğal Dil İşleme dersi bireysel proje ödevi.

> **Durum:** Taslak. Proje geliştirme aşamasındadır.

## Ne yapar?

Kullanıcı doğal dilde bir istek yazar (ör. *"Bu hafta sonu İstanbul'da 300 TL altı bir konser bul ve bilet al"*).
Agent, isteği anlar ve MCP araçlarını kullanarak etkinlikleri arar, kontenjanı kontrol eder ve sonuca göre karar verir:

- Yer varsa bilet alır.
- Etkinlik doluysa kullanıcıyı **bekleme listesine ekler** ya da **benzer bir etkinlik önerir**.

## Mimari (özet)

```
Kullanıcı ──► Agent (kendi agent döngümüz + LLM)
                 │
                 ▼  MCP protokolü (stdio)
             MCP Client ──► MCP Server ──► SQLite
```

- LLM veritabanına doğrudan erişmez; tüm erişim MCP araçlarından geçer.
- Agent araçları MCP üzerinden keşfeder (`list_tools`) ve çağırır (`call_tool`).

### MCP araçları

| Araç | Görevi |
|---|---|
| `etkinlik_ara` | Kategori, şehir, tarih ve bütçeye göre etkinlik bulur |
| `kontenjan_kontrol` | Kalan yer sayısını döndürür |
| `bilet_al` | Kontenjanı transaction içinde yeniden kontrol edip bilet oluşturur |
| `bekleme_listesine_ekle` | Dolu etkinlikte kullanıcıyı sıraya ekler |
| `benzer_etkinlik_oner` | Aynı kategoride veya yakın tarihte alternatif etkinlikler bulur |

## Klasör yapısı

```
src/eventmate/
├── main.py
├── agent/          orchestrator, prompts, state
├── mcp_client/     MCP istemcisi
├── mcp_server/     MCP sunucusu ve araçlar
└── database/       bağlantı, şema, seed, repository'ler
data/               sentetik etkinlik verisi
tests/              unit/, integration/
```

## Kurulum (Windows, cmd)

```cmd
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
copy .env.example .env
```

Ardından `.env` dosyasına kendi API anahtarınızı yazın.

> Not: Komutlar `python -m ...` biçiminde çalıştırılır (ör. `python -m pytest`).

## Çalıştırma

_Henüz eklenmedi._

## Testler

```cmd
python -m pytest
```

## Teknolojiler

- Python 3.14, MCP Python SDK v2 (`mcp`)
- SQLite (`sqlite3`)
- `rich` (terminal arayüzü), `python-dotenv`, `pytest`
