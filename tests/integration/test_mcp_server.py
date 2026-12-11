"""MCP sunucusu entegrasyon testleri.

Sunucu gerçek bir alt süreç olarak başlatılır (python -m eventmate.mcp_server.server)
ve MCP SDK'nın Client'ı ile stdio üzerinden konuşulur; agent'ın kullanacağı yol budur.
Her test seed edilmiş geçici bir veritabanı kullanır (DB_PATH ortam değişkeni).
"""

import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from eventmate.database.connection import PROJECT_ROOT

pytestmark = pytest.mark.anyio

TOOL_NAMES = {"etkinlik_ara", "kontenjan_kontrol", "bilet_al", "bekleme_listesine_ekle", "benzer_etkinlik_oner"}


@asynccontextmanager
async def connect(db_path: Path):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "eventmate.mcp_server.server"],
        env={"DB_PATH": str(db_path), "PYTHONPATH": str(PROJECT_ROOT / "src")},
        cwd=str(PROJECT_ROOT),
    )
    async with Client(params, read_timeout_seconds=30) as client:
        yield client


async def call(client, name: str, arguments: dict) -> dict:
    result = await client.call_tool(name, arguments)
    assert result.is_error is False, result.content
    return result.structured_content


# --- Araç keşfi ---

async def test_list_tools_returns_five_tools_with_descriptions(db_path):
    async with connect(db_path) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}

    assert set(tools) == TOOL_NAMES
    for tool in tools.values():
        assert tool.description
        for prop in tool.input_schema["properties"].values():
            assert prop.get("description"), f"{tool.name} parametresinde açıklama eksik"

    search_doc = tools["etkinlik_ara"].description
    for category in [
        "Konser ve müzik etkinlikleri", "Tiyatro ve sahne sanatları", "Spor etkinlikleri",
        "Eğitim ve seminerler", "Teknoloji ve yazılım etkinlikleri", "Atölyeler",
        "Festival ve fuarlar", "Üniversite ve kulüp etkinlikleri",
    ]:
        assert category in search_doc
    assert "kontenjan_kontrol" in tools["bilet_al"].description
    assert "onay" in tools["bilet_al"].description
    assert set(tools["bilet_al"].input_schema["required"]) == {"etkinlik_id", "kullanici_id"}


async def test_tool_annotations(db_path):
    async with connect(db_path) as client:
        tools = {t.name: t.annotations for t in (await client.list_tools()).tools}

    for name in ("etkinlik_ara", "kontenjan_kontrol", "benzer_etkinlik_oner"):
        assert tools[name].read_only_hint is True
    assert tools["bilet_al"].read_only_hint is False
    assert tools["bilet_al"].destructive_hint is True
    assert tools["bekleme_listesine_ekle"].read_only_hint is False
    assert tools["bekleme_listesine_ekle"].destructive_hint is False


# --- etkinlik_ara ---

async def test_etkinlik_ara_success(db_path):
    async with connect(db_path) as client:
        result = await call(client, "etkinlik_ara", {"kategori": "konser ve müzik etkinlikleri", "sehir": "istanbul"})
        free = await call(client, "etkinlik_ara", {"max_fiyat": 0, "sadece_musait": True, "limit": 50})
        empty = await call(client, "etkinlik_ara", {"sehir": "Hakkari"})

    assert result["success"] is True
    assert [e["event_id"] for e in result["events"]] == [1, 2, 3]
    assert all(e["price"] == 0 and e["remaining"] > 0 for e in free["events"])
    assert empty["success"] is True and empty["count"] == 0
    assert "message" in empty


async def test_etkinlik_ara_errors(db_path):
    async with connect(db_path) as client:
        bad_category = await call(client, "etkinlik_ara", {"kategori": "Konser"})
        bad_date = await call(client, "etkinlik_ara", {"baslangic_tarihi": "15.03.2027"})
        past = await call(client, "etkinlik_ara", {"bitis_tarihi": "2020-01-01"})
        reversed_range = await call(client, "etkinlik_ara", {"baslangic_tarihi": "2027-05-01", "bitis_tarihi": "2027-04-01"})
        bad_limit = await call(client, "etkinlik_ara", {"limit": 500})

    assert bad_category["error"] == "INVALID_CATEGORY"
    assert "Atölyeler" in bad_category["message"]  # geçerli kategoriler listelenir
    assert bad_date["error"] == "INVALID_DATE"
    assert past["error"] == "PAST_DATE"
    assert reversed_range["error"] == "INVALID_DATE"
    assert bad_limit["error"] == "INVALID_PARAMETER"
    for r in (bad_category, bad_date, past, reversed_range, bad_limit):
        assert r["success"] is False and r["message"]


# --- kontenjan_kontrol ---

async def test_kontenjan_kontrol_success(db_path):
    async with connect(db_path) as client:
        full = await call(client, "kontenjan_kontrol", {"etkinlik_id": 1})
        open_ = await call(client, "kontenjan_kontrol", {"etkinlik_id": 2})
        cancelled = await call(client, "kontenjan_kontrol", {"etkinlik_id": 8})

    assert full["is_full"] is True and full["can_buy"] is False and full["remaining"] == 0
    assert open_["remaining"] == 2 and open_["can_buy"] is True
    assert cancelled["status"] == "iptal" and cancelled["can_buy"] is False


async def test_kontenjan_kontrol_error(db_path):
    async with connect(db_path) as client:
        result = await call(client, "kontenjan_kontrol", {"etkinlik_id": 9999})
    assert result["success"] is False and result["error"] == "EVENT_NOT_FOUND"


# --- bilet_al ---

async def test_bilet_al_success(db_path):
    async with connect(db_path) as client:
        result = await call(client, "bilet_al", {"etkinlik_id": 2, "kullanici_id": 1})
        after = await call(client, "kontenjan_kontrol", {"etkinlik_id": 2})

    assert result["success"] is True
    assert result["ticket_code"].startswith("EVM-")
    assert after["remaining"] == 1


async def test_bilet_al_errors(db_path):
    async with connect(db_path) as client:
        sold_out = await call(client, "bilet_al", {"etkinlik_id": 1, "kullanici_id": 1})
        await call(client, "bilet_al", {"etkinlik_id": 3, "kullanici_id": 1})
        second = await call(client, "bilet_al", {"etkinlik_id": 3, "kullanici_id": 1})
        cancelled = await call(client, "bilet_al", {"etkinlik_id": 8, "kullanici_id": 1})
        no_user = await call(client, "bilet_al", {"etkinlik_id": 3, "kullanici_id": 999})

    assert sold_out["error"] == "SOLD_OUT"
    assert second["error"] == "ALREADY_HAS_TICKET"
    assert cancelled["error"] == "EVENT_NOT_ACTIVE"
    assert no_user["error"] == "USER_NOT_FOUND"


# --- bekleme_listesine_ekle ---

async def test_bekleme_listesine_ekle_success(db_path):
    async with connect(db_path) as client:
        result = await call(client, "bekleme_listesine_ekle", {"etkinlik_id": 1, "kullanici_id": 4})
    assert result["success"] is True
    assert result["position"] == 3  # seed'de 2 kişi zaten sırada


async def test_bekleme_listesine_ekle_errors(db_path):
    async with connect(db_path) as client:
        has_seats = await call(client, "bekleme_listesine_ekle", {"etkinlik_id": 3, "kullanici_id": 1})
        already = await call(client, "bekleme_listesine_ekle", {"etkinlik_id": 1, "kullanici_id": 2})
        missing = await call(client, "bekleme_listesine_ekle", {"etkinlik_id": 9999, "kullanici_id": 1})

    assert has_seats["error"] == "SEATS_AVAILABLE"
    assert already["error"] == "ALREADY_IN_WAITING_LIST" and already["position"] == 1
    assert missing["error"] == "EVENT_NOT_FOUND"


# --- benzer_etkinlik_oner ---

async def test_benzer_etkinlik_oner_success(db_path):
    async with connect(db_path) as client:
        result = await call(client, "benzer_etkinlik_oner", {"etkinlik_id": 1})

    assert result["success"] is True
    assert result["reference_event"]["event_id"] == 1
    assert [e["event_id"] for e in result["events"][:2]] == [2, 3]  # aynı kategori + İstanbul
    assert all(e["remaining"] > 0 and e["event_id"] != 1 for e in result["events"])


async def test_benzer_etkinlik_oner_errors(db_path):
    async with connect(db_path) as client:
        missing = await call(client, "benzer_etkinlik_oner", {"etkinlik_id": 9999})
        bad_window = await call(client, "benzer_etkinlik_oner", {"etkinlik_id": 1, "gun_araligi": 100})

    assert missing["error"] == "EVENT_NOT_FOUND"
    assert bad_window["error"] == "INVALID_PARAMETER"


# --- Protokol düzeyi hata ---

async def test_wrong_argument_type_is_reported_and_server_keeps_running(db_path):
    """Şemaya uymayan argümanı SDK reddeder (is_error); sunucu çökmez, sonraki çağrılar çalışır."""
    async with connect(db_path) as client:
        bad = await client.call_tool("kontenjan_kontrol", {"etkinlik_id": "abc"})
        missing = await client.call_tool("bilet_al", {"etkinlik_id": 2})
        ok = await call(client, "kontenjan_kontrol", {"etkinlik_id": 2})

    assert bad.is_error is True
    assert missing.is_error is True
    assert ok["success"] is True
