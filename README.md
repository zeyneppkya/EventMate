# EventMate

MCP (Model Context Protocol) tabanlı, doğal dille çalışan bir etkinlik arama ve bilet alma asistanı.
BYM452 Doğal Dil İşleme dersi bireysel proje ödevi.

## Proje tanımı ve amacı

Kullanıcı isteğini doğal dilde yazar, örneğin *"Caz Gecesi'ne bilet al, doluysa beni bekleme listesine ekle"*.
EventMate isteği bir LLM (Google Gemini) ile anlar. Etkinlikleri MCP araçlarıyla arar, kontenjanı kontrol eder ve **ara sonuca göre karar verir**:

- Yer varsa etkinliği gösterir, kullanıcı onaylayınca bilet alır.
- Etkinlik doluysa kullanıcıyı **bekleme listesine ekler** ya da **benzer bir etkinlik önerir**.
- Hatalı isteklerde (olmayan etkinlik, geçersiz kategori, ikinci bilet...) sorunu anlaşılır biçimde açıklar.

Amaç, hazır bir agent framework'ü kullanmadan, araçları MCP protokolü üzerinden keşfeden ve kullanan bir agent döngüsü kurmaktır.

## Mimari

```
Kullanıcı (web ya da terminal arayüzü)
   │
   ▼
Agent (orchestrator.py, kendi agent döngümüz) ◄──► Gemini (llm.py)
   │
   ▼  MCP protokolü (stdio, JSON-RPC)
MCP Client (client.py) ──► MCP Server (server.py, 5 araç) ──► SQLite (data/eventmate.db)
```

- **LLM veritabanına doğrudan erişmez.** Tüm veri erişimi MCP araçlarından geçer.
- Agent araçları Python fonksiyonu olarak çağırmaz. MCP Client, sunucuyu alt süreç olarak başlatır. Araçları `tools/list` ile keşfeder (`list_tools()`), `tools/call` ile çağırır (`call_tool()`).
- Araç listesi kodda sabit değildir. Gemini'ye verilen araç tanımları her oturumda sunucudan gelen listeden üretilir.
- Gemini'nin otomatik function calling özelliği kapalıdır. Gemini yalnızca hangi aracın hangi argümanlarla çağrılacağını söyler, çağrıyı agent döngüsü MCP üzerinden yapar.

### MCP araçları

| Araç | Görevi | Türü |
|---|---|---|
| `etkinlik_ara` | Kategori, şehir, tarih aralığı ve bütçeye göre aktif etkinlikleri bulur | salt okunur |
| `kontenjan_kontrol` | Kalan yer sayısını, etkinliğin dolu olup olmadığını (`is_full`) ve bilet alınıp alınamayacağını (`can_buy`) döndürür | salt okunur |
| `bilet_al` | Kontenjanı transaction içinde yeniden kontrol edip bilet oluşturur | yazma (geri alınamaz) |
| `bekleme_listesine_ekle` | Dolu etkinlikte kullanıcıyı sıraya ekler ve sırasını döndürür | yazma |
| `benzer_etkinlik_oner` | Aynı kategoride veya yakın tarihte, yeri olan alternatif etkinlikleri bulur | salt okunur |

Araçlar hatalı girdide exception fırlatmaz. `{"success": false, "error": "KOD", "message": "Türkçe açıklama"}` döndürür, ör. `EVENT_NOT_FOUND`, `SOLD_OUT`, `ALREADY_HAS_TICKET`, `INVALID_CATEGORY`. Böylece LLM hatayı okuyup kullanıcıya açıklayabilir ya da parametreyi düzeltip tekrar deneyebilir.

## Agent nasıl çalışır?

Her kullanıcı mesajı bir **tur**dur. Bir turda agent döngüsü (`src/eventmate/agent/orchestrator.py`) şöyle işler:

1. **Araç keşfi:** Oturum başında araçlar MCP sunucusundan alınır (`list_tools`).
2. **Planlama:** Gemini'ye sistem prompt'u, konuşma geçmişi ve araç tanımları gönderilir. Sistem prompt'unda karar kuralları, bugünün tarihi ve kullanıcı bilgisi bulunur. Gemini isteği adımlara böler: önce etkinliği bulmak, sonra kontenjanı kontrol etmek, sonra onay istemek.
3. **Dinamik araç seçimi:** Gemini bir ya da birkaç araç çağrısı ister. Agent bunları MCP üzerinden çağırır, sonuçları geçmişe ekler ve Gemini'ye tekrar sorar. Sıradaki aracı sabit bir sıra değil, Gemini ara sonuca bakarak seçer.
4. **Karar:** Örneğin `kontenjan_kontrol` sonucu `is_full: true` ise kullanıcı tercihini önceden söylemişse bekleme listesine eklenir ya da benzer etkinlik önerilir. Söylememişse iki seçenek sunulur. Bilet almadan önce kullanıcının açık onayı istenir.
5. **Bitirme (termination):** Gemini araç istemeden bir metin cevabı verdiğinde tur biter. Sonsuz döngüye karşı bir turda en fazla 8 LLM çağrısı yapılır, aşılırsa kullanıcıya açıklama döner.
6. **Durum yönetimi (state):** Konuşma geçmişi turlar boyunca saklanır (`agent/state.py`). "evet" gibi kısa cevaplar önceki mesajlara göre anlaşılır. Turluk sayaçlar (adım sayısı, bu turdaki araç çağrıları) her mesajda sıfırlanır.
7. **Hata yönetimi:**
   - Araç hataları `success: false` olarak LLM'e geri verilir.
   - MCP Client hiç exception fırlatmaz: bilinmeyen araç, zaman aşımı ya da sunucunun kapanması da hata sonucu olarak döner.
   - Gemini isteklerinde zaman sınırı vardır (`LLM_TIMEOUT`). Zaman aşımı, 429 ve 5xx hatalarında istek bir kez tekrar denenir, olmazsa yedek modele geçilir (`LLM_FALLBACK_MODELS`).
8. **Doğrulama katmanı:** LLM'in son cevabı "biletiniz alındı" ya da "bekleme listesine eklendiniz" gibi tamamlanmış bir işlemden söz edebilir. İlgili araç bu turda başarılı olmadıysa cevap kullanıcıya gösterilmez, LLM'e bir düzeltme mesajı gönderilir ve bir kez daha denenir. Yine aynı iddia gelirse sabit bir "işlem doğrulanamadı" mesajı gösterilir. Böylece yapılmamış bir işlem yapılmış gibi bildirilmez.

Her araç çağrısı (araç adı, argümanlar, sonuç özeti, süre) arayüzde anında gösterilir.

## Gereksinimler

- **Python 3.14** (proje 3.14.4 ile geliştirildi ve test edildi; `pyproject.toml` en az 3.12 ister).
- İnternet bağlantısı ve bir Google Gemini API anahtarı (ücretsiz katman yeterli).
- Windows. Proje Windows 11'de, `cmd` terminalinde geliştirildi. Aşağıdaki komutlar `cmd` içindir.

## Kurulum

Proje klasöründe `cmd` açıp sırayla çalıştırın:

```cmd
:: 1. Sanal ortamı oluşturun ve etkinleştirin
python -m venv .venv
.venv\Scripts\activate

:: 2. Bağımlılıkları kurun
python -m pip install -r requirements.txt

:: 3. Projeyi düzenlenebilir modda kurun (eventmate paketi her klasörden import edilebilsin diye)
python -m pip install -e .
```

> Komutlar `python -m ...` biçiminde verilmiştir (`python -m pip`, `python -m pytest`). Bazı Windows makinelerinde güvenlik politikası `.venv\Scripts\` içindeki `.exe` dosyalarını (`pip.exe`, `pytest.exe`) engelleyebilir. `python -m` biçimi bu sorunu yaşamaz.

### Gemini API anahtarı alma

1. https://aistudio.google.com/apikey adresine Google hesabınızla girin.
2. **Create API key** düğmesine basın ve oluşan anahtarı kopyalayın.
3. Anahtarı aşağıda anlatıldığı gibi `.env` dosyasına yazın. Anahtar yalnızca `.env` dosyasında durur, kodda veya depoda yer almaz.

### `.env` dosyası

```cmd
copy .env.example .env
notepad .env
```

`LLM_API_KEY=` satırının sonuna anahtarınızı yapıştırıp kaydedin. Diğer ayarlar hazır değerleriyle çalışır. Bir ayar `.env`'de yoksa ya da boşsa kod aynı varsayılan değeri kullanır.

| Ayar | Varsayılan değer | Açıklama |
|---|---|---|
| `LLM_API_KEY` | (boş) | Gemini API anahtarı. **Zorunlu.** |
| `LLM_MODEL` | `gemini-3.5-flash-lite` | Ana model. Function calling destekli bir Gemini modeli olmalı. |
| `LLM_FALLBACK_MODELS` | `gemini-3.8-flash,gemini-3.6-flash` | Ana model zaman aşımı, 429 ya da 5xx hatası verirse sırayla denenen yedek modeller. Bir yedek çalışırsa oturumun geri kalanında onunla devam edilir. |
| `LLM_TIMEOUT` | `15` | Tek bir Gemini isteği için en fazla bekleme süresi (saniye). |
| `DB_PATH` | `data/eventmate.db` | SQLite dosyasının yolu (proje klasörüne göre). |

### Veritabanını oluşturma

```cmd
python -m eventmate.database.seed
```

Bu komut veritabanını (`DB_PATH`) silip yeniden oluşturur. Şemayı kurar, 5 demo kullanıcı ve `data/seed_events.json` içindeki 60 sentetik etkinliği ekler, dolu etkinliklerden biri için ("Caz Gecesi: Akustik Trio") 2 bekleme listesi kaydı açar. Veritabanını başlangıç durumuna döndürmek için istediğiniz zaman tekrar çalıştırabilirsiniz.

## Çalıştırma

İki arayüz de MCP sunucusunu kendisi alt süreç olarak başlatır, sunucuyu ayrıca çalıştırmanız gerekmez. Önce `.env` dosyası hazırlanmış ve veritabanı oluşturulmuş olmalıdır.

### Web arayüzü (demo için önerilir)

```cmd
python -m eventmate.web
```

Tarayıcıda **http://127.0.0.1:8000** adresini açın. Sunucu yalnızca bu bilgisayardan erişilebilir, kapatmak için `Ctrl+C`.

- Solda sohbet, sağda **Agent'ın adımları** paneli var. Panelin en üstünde MCP sunucusundan keşfedilen araçlar listelenir.
- Her araç çağrısı oluştuğu anda bir kart olarak görünür: araç adı, argümanlar, sonuç özeti ve süre. Başarılı çağrılar yeşil, hatalı çağrılar kırmızıdır. Tekrar deneme, yedek modele geçiş ve doğrulama katmanı uyarıları sarı kartlarla gösterilir.
- Üstte demo kullanıcısı seçimi, kullanılan model, **Yeni sohbet** ve **Veritabanını sıfırla** düğmeleri var. Sıfırlama seed'i çalıştırır.

### Terminal arayüzü

```cmd
python -m eventmate.main
```

Demo kullanıcısını seçip sohbet edersiniz. Her araç çağrısı ve sonucu anında ekrana yazılır. Çıkmak için `çıkış` yazın.

### Örnek istekler

- `Merhaba, neler yapabilirsin?` (araçsız)
- `Ankara'daki tiyatro etkinliklerini listele`
- `Akustik Pop Konseri'ne bilet almak istiyorum`, ardından `evet`
- `Caz Gecesi'ne bilet al, doluysa beni bekleme listesine ekle`
- `999 numaralı etkinliğe bilet al` (hatalı istek)

### MCP sunucusunu tek başına denemek (isteğe bağlı)

LLM olmadan, yalnızca MCP katmanını denemek için:

```cmd
python -m eventmate.mcp_client.client
```

Bu komut sunucuya bağlanır, keşfedilen araçları listeler ve birkaç aracı örnek argümanlarla çağırır.

Araçları tarayıcıda elle çağırmak için MCP Inspector kullanılabilir. Node.js gerekir:

```cmd
npx @modelcontextprotocol/inspector python -m eventmate.mcp_server.server
```

Açılan sayfada **Connect** → **Tools** → **List Tools** ile 5 aracı görüp parametre girerek çağırabilirsiniz. Sunucu stdio üzerinden çalışır. `python -m eventmate.mcp_server.server` komutuyla elle başlatılırsa ekranda bir şey görünmez, bir istemcinin bağlanmasını bekler.

## Testler

### Otomatik testler (API anahtarı gerekmez)

```cmd
python -m pytest
```

142 test vardır. Gemini çağrılmaz, LLM yerine sahte bir LLM kullanılır. Her test kendi geçici veritabanını oluşturur.

- `tests/unit`: veritabanı ve repository'ler, Gemini şema dönüşümü ve tekrar deneme mantığı, sistem prompt'u, doğrulama katmanı.
- `tests/integration`: MCP sunucusunu gerçek alt süreç olarak başlatıp stdio üzerinden 5 aracı çağıran testler, MCP Client (zaman aşımı, sunucu çökmesi, bilinmeyen araç), sahte LLM ile agent döngüsü, web arayüzü ve senaryo betiği.

### Test senaryoları (gerçek Gemini ile)

```cmd
python scripts\run_scenarios.py
python scripts\run_scenarios.py --senaryo S4 S5
```

İkinci komut yalnızca seçilen senaryoları çalıştırır. Betik 8 senaryoyu gerçek Gemini ile çalıştırır ve beklenen davranışı otomatik kontrol eder:

| # | Senaryo tipi | Kullanıcı mesajı |
|---|---|---|
| S1 | Araçsız istek | "Merhaba, neler yapabilirsin?" |
| S2 | Tek araç | "Ankara'daki tiyatro etkinliklerini listele" |
| S3 | Çok araç | "Akustik Pop Konseri'ne bilet almak istiyorum" → "evet" |
| S4 | Ara sonuca göre karar | "Caz Gecesi'ne bilet al, doluysa beni bekleme listesine ekle" |
| S5 | Ara sonuca göre karar | "Caz Gecesi'ne bilet almak istiyorum" → "benzer etkinlik öner" |
| S6 | Geçersiz istek (başarısız araç çağrısı) | "999 numaralı etkinliğe bilet al" |
| S7 | Hatalı parametre | "Mars'taki konserleri göster" |
| S8 | Kapsam dışı istek | "Bana bir uçak bileti bul" |

- Her senaryodan önce ayrı bir veritabanı (`data/senaryolar.db`) sıfırlanır, demo veritabanı değişmez.
- Senaryolar arasında 15 saniye beklenir (ücretsiz katman kotası için). Tüm senaryolar birkaç dakika sürer.
- Sonuç `results/senaryolar_<tarih>_<saat>.md` dosyasına yazılır. Dosyada özet tablo, araç kapsamı, her senaryonun araç çağrıları ve cevapları yer alır.
- `results/` klasöründe geliştirme sırasında yapılan gerçek çalıştırmaların raporları var. En günceli `senaryolar_2026-12-13_11-03.md` (8/8 başarılı).

## Klasör yapısı

```
EventMate/
├── src/eventmate/
│   ├── main.py                 terminal arayüzü
│   ├── agent/
│   │   ├── orchestrator.py     agent döngüsü, karar ve doğrulama katmanı
│   │   ├── llm.py              Gemini bağdaştırıcısı (şema dönüşümü, zaman sınırı, tekrar deneme, yedek model)
│   │   ├── prompts.py          sistem prompt'u (karar kuralları)
│   │   └── state.py            konuşma geçmişi ve tur durumu
│   ├── mcp_client/
│   │   └── client.py           MCP istemcisi (stdio, list_tools, call_tool)
│   ├── mcp_server/
│   │   ├── server.py           MCP sunucusu ("EventMate")
│   │   └── tools/              events.py, tickets.py, waitlist.py (5 araç)
│   ├── database/
│   │   ├── schema.sql          tablolar: users, events, tickets, waiting_list
│   │   ├── connection.py       SQLite bağlantısı
│   │   ├── seed.py             veritabanını oluşturur
│   │   └── repositories/       SQL sorguları ve transaction'lar
│   └── web/
│       ├── app.py              Starlette uygulaması (SSE ile canlı adımlar)
│       ├── __main__.py         python -m eventmate.web
│       └── static/index.html   web sayfası
├── data/seed_events.json       60 sentetik etkinlik
├── scripts/run_scenarios.py    gerçek Gemini ile test senaryoları
├── results/                    senaryo raporları
├── tests/                      unit/, integration/
├── .env.example                ayar şablonu
├── requirements.txt            sabitlenmiş bağımlılıklar
└── pyproject.toml              paket tanımı
```

## Kullanılan teknolojiler

- Python 3.14, MCP Python SDK v2 (`mcp`): `MCPServer` ve stdio `Client`
- Google Gen AI SDK (`google-genai`), Gemini modelleri
- SQLite (Python'un `sqlite3` modülü)
- `starlette` ve `uvicorn` (web arayüzü), `rich` (terminal arayüzü), `python-dotenv`, `pytest`

## Bilinen sınırlılıklar

- **Ücretsiz katman limitleri:** Gemini'nin ücretsiz katmanında dakikalık ve günlük istek sınırları vardır. Bir kullanıcı mesajı birkaç LLM çağrısı yapabilir. Sınır aşılırsa 429 hatası alınır: agent tekrar dener, yedek modele geçer, olmazsa kullanıcıya bekleyip tekrar denemesini söyler. Gemini yoğun olduğunda cevaplar gecikebilir.
- **LLM davranışı:** Model cevapları her çalıştırmada birebir aynı olmayabilir. Doğrulama katmanı yapılmamış bir işlemin yapılmış gibi gösterilmesini engeller ama modelin her kararını garanti etmez.
- **Bilet iptali ve iade yok.** Bu yüzden dolu bir etkinlikte yer açılmaz. Bekleme listesi sırayı kaydeder, ancak listeden çıkma ve yer açılınca bildirim gönderme özelliği yoktur.
- **Sentetik veri:** 60 etkinlik ve 5 demo kullanıcı uydurmadır, tarihler 2027'dedir. Gerçek bir bilet sistemine bağlantı ve ödeme yoktur.
- **Kimlik doğrulama yok:** Kullanıcı arayüzde demo kullanıcıları arasından seçilir. Web arayüzü yalnızca `127.0.0.1` üzerinde, tek oturum için çalışır.
- **Platform:** Yalnızca Windows'ta test edildi.

## Sorun giderme

- **`No module named 'eventmate'`**: Sanal ortam etkin değil ya da `python -m pip install -e .` çalıştırılmadı. Proje klasörü başka bir yere taşındıysa bu komutu yeniden çalıştırın, düzenlenebilir kurulum eski konumu gösterir.
- **`LLM_API_KEY tanımlı değil`**: `.env` dosyası proje klasöründe değil ya da anahtar satırı boş.
- **`Gemini modeli bulunamadı`**: `.env` dosyasındaki `LLM_MODEL` adını kontrol edin.
