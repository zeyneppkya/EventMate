"""EventMateClient entegrasyon testleri (gerçek alt süreç + stdio)."""

from pathlib import Path

import pytest

from eventmate.mcp_client.client import EventMateClient

pytestmark = pytest.mark.anyio

TOOL_NAMES = {"etkinlik_ara", "kontenjan_kontrol", "bilet_al", "bekleme_listesine_ekle", "benzer_etkinlik_oner"}
FAKE_SERVER = str(Path(__file__).with_name("fake_server.py"))


def client_for(db_path: Path, **kwargs) -> EventMateClient:
    return EventMateClient(env={"DB_PATH": str(db_path)}, **kwargs)


def _contains_key(obj, key: str) -> bool:
    if isinstance(obj, dict):
        return key in obj or any(_contains_key(v, key) for v in obj.values())
    if isinstance(obj, list):
        return any(_contains_key(v, key) for v in obj)
    return False


# --- Tool Discovery ---

async def test_list_tools_simple_format(db_path):
    async with client_for(db_path) as client:
        tools = await client.list_tools()

    assert {t["name"] for t in tools} == TOOL_NAMES
    for tool in tools:
        assert set(tool) == {"name", "description", "parameters"}
        assert tool["description"]
        assert tool["parameters"]["type"] == "object"
        assert not _contains_key(tool["parameters"], "title")  # pydantic gürültüsü temizlendi
    bilet_al = next(t for t in tools if t["name"] == "bilet_al")
    assert set(bilet_al["parameters"]["required"]) == {"etkinlik_id", "kullanici_id"}
    assert bilet_al["parameters"]["properties"]["etkinlik_id"]["type"] == "integer"


async def test_tool_list_comes_from_server_not_code():
    """Farklı bir sunucuya bağlanınca farklı araç listesi gelir: liste kodda sabit değil."""
    async with EventMateClient(args=[FAKE_SERVER]) as client:
        names = {t["name"] for t in await client.list_tools()}
    assert names == {"yavas_arac", "cokert"}


# --- Başarılı çağrı ve çağrı kaydı ---

async def test_call_tool_returns_dict_and_logs_call(db_path):
    async with client_for(db_path) as client:
        result = await client.call_tool("kontenjan_kontrol", {"etkinlik_id": 1})
        search = await client.call_tool("etkinlik_ara", {"sehir": "Ankara", "limit": 3})

    assert result["success"] is True and result["is_full"] is True
    assert search["count"] == 3

    assert [r.tool for r in client.call_log] == ["kontenjan_kontrol", "etkinlik_ara"]
    first = client.call_log[0]
    assert first.arguments == {"etkinlik_id": 1}
    assert first.result == result
    assert first.success is True
    assert first.duration_ms > 0


async def test_call_tool_discovers_tools_automatically(db_path):
    """list_tools() çağrılmadan da call_tool çalışır (önce sunucudan keşfeder)."""
    async with client_for(db_path) as client:
        result = await client.call_tool("benzer_etkinlik_oner", {"etkinlik_id": 1})
    assert result["success"] is True


async def test_tool_level_error_is_passed_through(db_path):
    async with client_for(db_path) as client:
        result = await client.call_tool("bilet_al", {"etkinlik_id": 9999, "kullanici_id": 1})
    assert result["success"] is False and result["error"] == "EVENT_NOT_FOUND"
    assert client.call_log[0].success is False


# --- Hata durumları: exception yerine {success: false, ...} ---

async def test_unknown_tool(db_path):
    async with client_for(db_path) as client:
        result = await client.call_tool("bilet_iptal", {"bilet_id": 1})
    assert result["success"] is False and result["error"] == "UNKNOWN_TOOL"
    assert "etkinlik_ara" in result["message"]  # mevcut araçlar listelenir
    assert client.call_log[0].tool == "bilet_iptal"  # başarısız çağrı da kaydedilir


async def test_sdk_rejected_arguments(db_path):
    async with client_for(db_path) as client:
        wrong_type = await client.call_tool("kontenjan_kontrol", {"etkinlik_id": "abc"})
        missing = await client.call_tool("bilet_al", {"etkinlik_id": 2})
        still_ok = await client.call_tool("kontenjan_kontrol", {"etkinlik_id": 2})

    assert wrong_type["success"] is False and wrong_type["error"] == "TOOL_REJECTED"
    assert missing["error"] == "TOOL_REJECTED"
    assert wrong_type["message"]
    assert still_ok["success"] is True


async def test_timeout():
    async with EventMateClient(args=[FAKE_SERVER], timeout_seconds=1) as client:
        result = await client.call_tool("yavas_arac", {"saniye": 10})
    assert result["success"] is False and result["error"] == "TIMEOUT"
    assert client.call_log[0].duration_ms < 5000


async def test_server_crash():
    async with EventMateClient(args=[FAKE_SERVER], timeout_seconds=10) as client:
        crashed = await client.call_tool("cokert")
        after = await client.call_tool("yavas_arac", {"saniye": 0})

    assert crashed["success"] is False and crashed["error"] == "SERVER_UNAVAILABLE"
    assert after["success"] is False and after["error"] == "SERVER_UNAVAILABLE"
    assert len(client.call_log) == 2


async def test_using_client_outside_context_manager_is_a_programming_error():
    client = EventMateClient()
    with pytest.raises(RuntimeError):
        await client.list_tools()
