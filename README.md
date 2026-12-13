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
├── web/            web arayüzü (Starlette + tek HTML sayfası)
└── database/       bağlantı, şema, seed, repository'ler
data/               sentetik etkinlik verisi
tests/              unit/, integration/
```

## Kurulum (Windows, cmd)

```cmd
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
python -m pip install -e .
copy .env.example .env
```

Ardından `.env` dosyasına kendi API anahtarınızı yazın.

`python -m pip install -e .` projeyi düzenlenebilir modda kurar. Böylece `eventmate` paketi her klasörden import edilebilir ve kodda yapılan değişiklikler yeniden kurulum gerektirmez.

> Not: Komutlar `python -m ...` biçiminde çalıştırılır (ör. `python -m pytest`).

### Veritabanını oluşturma

```cmd
python -m eventmate.database.seed
```

Bu komut `data/eventmate.db` dosyasını (veya `.env` içindeki `DB_PATH`) silip yeniden oluşturur: şemayı kurar, 5 demo kullanıcı, `data/seed_events.json` içindeki 60 etkinliği ve dolu bir etkinlik için 2 bekleme listesi kaydını ekler. Veritabanını başlangıç durumuna döndürmek için istediğiniz zaman tekrar çalıştırabilirsiniz.

## Çalıştırma

İki arayüzden önce `.env` dosyasında `LLM_API_KEY` olmalı ve veritabanı oluşturulmuş olmalı (`python -m eventmate.database.seed`). İki arayüz de MCP sunucusunu kendisi başlatır.

### Terminal arayüzü

```cmd
python -m eventmate.main
```

Demo kullanıcısını seçip sohbet edersiniz. Her araç çağrısı ve sonucu anında ekrana yazılır. Çıkmak için `çıkış` yazın.

### Web arayüzü

```cmd
python -m eventmate.web
```

Tarayıcıda **http://127.0.0.1:8000** adresini açın (yalnızca bu bilgisayardan erişilebilir, kapatmak için `Ctrl+C`).

- Solda sohbet, sağda "Agent'ın adımları" paneli var. Her araç çağrısı oluştuğu anda bir kart olarak görünür: araç adı, argümanlar, sonuç özeti ve süre. Başarılı çağrılar yeşil, hatalı çağrılar kırmızı gösterilir. Tekrar deneme, yedek modele geçiş ve güvenlik kontrolü uyarıları sarı kartlardır.
- Üstte demo kullanıcısı seçimi, kullanılan model, **Yeni sohbet** ve **Veritabanını sıfırla** düğmeleri var. Sıfırlama, seed'i çalıştırarak veritabanını başlangıç durumuna döndürür; demodan önce kullanılır.

### MCP sunucusu

```cmd
python -m eventmate.mcp_server.server
```

Sunucu stdio üzerinden çalışır: bir MCP istemcisinin (agent ya da Inspector) onu alt süreç olarak başlatması beklenir. Elle başlatınca ekranda bir şey görünmez, `Ctrl+C` ile kapatılır.

### Araçları elle denemek (MCP Inspector)

```cmd
.venv\Scripts\activate
npx @modelcontextprotocol/inspector python -m eventmate.mcp_server.server
```

Tarayıcıda açılan Inspector'da **Connect** → **Tools** → **List Tools** ile 5 aracı görebilir, parametre girip çağırabilirsiniz.

- Node.js gerekir (`npx`). İlk çalıştırmada Inspector paketi npm'den indirilir.
- Neden `mcp dev` değil? SDK dokümantasyonu `uv run mcp dev server.py` komutunu gösteriyor. Ama bu komut `mcp` exe'sini çağırıyor (Windows Device Guard engelliyor). Ayrıca sunucuyu projemizin kurulu olmadığı ayrı bir `uv` ortamında başlatıyor. SDK 2.3.0'da `python -m mcp` da yok (paketin `__main__` modülü bulunmuyor). Inspector'a sunucu komutunu doğrudan vermek bu sorunların hepsini aşıyor.

## Testler

```cmd
python -m pytest
```

- `tests/unit`: veritabanı ve repository testleri.
- `tests/integration`: sunucuyu alt süreç olarak başlatıp MCP Client ile stdio üzerinden 5 aracı çağıran testler.

## Teknolojiler

- Python 3.14, MCP Python SDK v2 (`mcp`)
- SQLite (`sqlite3`)
- `rich` (terminal arayüzü), `python-dotenv`, `pytest`
