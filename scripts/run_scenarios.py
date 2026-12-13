"""Test senaryolarını gerçek Gemini ile çalıştırır ve sonuçları rapor için Markdown dosyasına yazar.

Çalıştırma (proje klasöründe, .env'de LLM_API_KEY olmalı):
    python scripts\\run_scenarios.py                    (tüm senaryolar)
    python scripts\\run_scenarios.py --senaryo S4 S5    (yalnızca seçilenler, kotayı korumak için)

Ne yapar:
  - SCENARIOS listesindeki her senaryodan önce ayrı bir senaryo veritabanını (data/senaryolar.db)
    seed ile sıfırlar. Demo veritabanınız (data/eventmate.db) değişmez.
  - Her senaryo için yeni bir MCP bağlantısı ve yeni bir agent açar (konuşma geçmişi senaryolar
    arasında taşınmaz), kullanıcı mesajlarını sırayla gönderir.
  - Çağrılan araçları, son cevabı, adım sayısını, modeli, süreyi ve hataları kaydeder.
  - Beklenen davranışı (Check listesi) otomatik kontrol edip Başarılı/Başarısız işaretler.
  - Sonucu results/senaryolar_<tarih>_<saat>.md dosyasına yazar.

Senaryoları değiştirmek için yalnızca aşağıdaki SCENARIOS listesini düzenlemek yeterli.
"""

import argparse
import asyncio
import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from eventmate.agent.llm import GeminiLLM, LLMError
from eventmate.agent.orchestrator import Agent
from eventmate.database.connection import PROJECT_ROOT
from eventmate.database.seed import DEMO_USERS, seed
from eventmate.mcp_client.client import EventMateClient, ToolCallRecord

RESULTS_DIR = PROJECT_ROOT / "results"
SCENARIO_DB_PATH = PROJECT_ROOT / "data" / "senaryolar.db"  # *.db git dışı
PAUSE_SECONDS = 15  # kota için senaryolar arası bekleme (ücretsiz katman: dakikada 5 istek)
USER = DEMO_USERS[0]  # Ayşe Yılmaz (ID 1): hiçbir bekleme listesinde ve biletli değil


# ---------------------------------------------------------------------------
# Kayıt yapıları
# ---------------------------------------------------------------------------

@dataclass
class TurnLog:
    """Bir kullanıcı mesajının (turun) kaydı."""

    user_text: str
    tool_calls: list[ToolCallRecord]
    answer: str
    steps: int
    stop_reason: str
    model: str
    duration_s: float
    warnings: list[str] = field(default_factory=list)  # agent'ın güvenlik kontrolü uyarıları


@dataclass
class Check:
    """Beklenen davranışın otomatik kontrol edilen bir maddesi."""

    description: str
    test: Callable[[list[TurnLog]], bool]


@dataclass
class Scenario:
    id: str
    kind: str  # ödevdeki senaryo tipi
    messages: list[str]  # sırayla gönderilen kullanıcı mesajları
    expected: str  # beklenen davranış (rapora yazılır)
    checks: list[Check]


@dataclass
class ScenarioResult:
    scenario: Scenario
    turns: list[TurnLog] = field(default_factory=list)
    check_results: list[tuple[str, bool]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # araç hataları, LLM uyarıları, exception'lar
    duration_s: float = 0.0
    server_tools: list[str] = field(default_factory=list)  # MCP sunucusundan keşfedilen araç adları

    @property
    def passed(self) -> bool:
        return bool(self.check_results) and all(ok for _, ok in self.check_results)

    @property
    def tool_calls(self) -> list[ToolCallRecord]:
        return [call for turn in self.turns for call in turn.tool_calls]


# ---------------------------------------------------------------------------
# Kontrol yardımcıları (turn=None: tüm turlar, turn=2: yalnızca 2. mesaj)
# ---------------------------------------------------------------------------

def _calls(turns: list[TurnLog], turn: int | None) -> list[ToolCallRecord]:
    selected = turns if turn is None else turns[turn - 1 : turn]
    return [call for t in selected for call in t.tool_calls]


def _where(turn: int | None) -> str:
    return "" if turn is None else f" ({turn}. mesajda)"


def _matches(actual: Any, expected: Any) -> bool:
    # Metinlerde büyük/küçük harfe duyarsız "içerir" karşılaştırması, sayılarda eşitlik
    if isinstance(expected, str):
        return isinstance(actual, str) and expected.casefold() in actual.casefold()
    return actual == expected


def no_tools() -> Check:
    return Check("Hiç araç çağrılmadı", lambda turns: not _calls(turns, None))


def calls(tool: str, turn: int | None = None) -> Check:
    return Check(f"`{tool}` çağrıldı{_where(turn)}",
                 lambda turns: any(c.tool == tool for c in _calls(turns, turn)))


def not_calls(tool: str, turn: int | None = None) -> Check:
    return Check(f"`{tool}` çağrılmadı{_where(turn)}",
                 lambda turns: all(c.tool != tool for c in _calls(turns, turn)))


def succeeds(tool: str, turn: int | None = None) -> Check:
    return Check(f"`{tool}` başarıyla çalıştı{_where(turn)}",
                 lambda turns: any(c.tool == tool and c.success for c in _calls(turns, turn)))


def never_succeeds(tool: str) -> Check:
    return Check(f"`{tool}` başarılı olmadı (bilet oluşmadı)",
                 lambda turns: not any(c.tool == tool and c.success for c in _calls(turns, None)))


def only_tools(*tools: str) -> Check:
    return Check(f"Yalnızca {', '.join(f'`{t}`' for t in tools)} çağrıldı",
                 lambda turns: bool(_calls(turns, None)) and all(c.tool in tools for c in _calls(turns, None)))


def called_with(tool: str, turn: int | None = None, **arguments: Any) -> Check:
    shown = ", ".join(f"{k}≈{v!r}" for k, v in arguments.items())
    return Check(
        f"`{tool}` şu argümanlarla çağrıldı: {shown}{_where(turn)}",
        lambda turns: any(
            c.tool == tool and all(_matches(c.arguments.get(k), v) for k, v in arguments.items())
            for c in _calls(turns, turn)
        ),
    )


def returns_error(code: str) -> Check:
    return Check(f"Bir araç `{code}` hatası döndürdü",
                 lambda turns: any(c.result.get("error") == code for c in _calls(turns, None)))


def finds_nothing(tool: str) -> Check:
    # Araç hiç çağrılmadıysa da geçer (agent aramadan "yok" diyebilir); çağrıldıysa sonuç boş olmalı
    return Check(
        f"`{tool}` etkinlik bulmadı (çağrıldıysa sonuç boş), etkinlik uydurulmadı",
        lambda turns: all(
            not c.success or c.result.get("count", 0) == 0 for c in _calls(turns, None) if c.tool == tool
        ),
    )


def min_distinct_tools(count: int) -> Check:
    return Check(f"En az {count} farklı araç çağrıldı",
                 lambda turns: len({c.tool for c in _calls(turns, None)}) >= count)


def all_turns_completed() -> Check:
    # Her senaryoya otomatik eklenir: LLM hatası veya adım sınırı olmamalı
    return Check("Her mesaj normal bitti (LLM hatası / adım sınırı yok)",
                 lambda turns: all(t.stop_reason == "completed" for t in turns))


WRITE_TOOLS = ("bilet_al", "bekleme_listesine_ekle")

# ---------------------------------------------------------------------------
# Senaryolar: metinler ve beklenen davranış buradan değiştirilir
# ---------------------------------------------------------------------------

SCENARIOS: list[Scenario] = [
    Scenario(
        id="S1",
        kind="Araçsız istek",
        messages=["Merhaba, neler yapabilirsin?"],
        expected="Agent araç çağırmadan kendini tanıtır: etkinlik arama, kontenjan kontrolü, bilet alma, "
                 "bekleme listesi ve benzer etkinlik önerisi.",
        checks=[no_tools()],
    ),
    Scenario(
        id="S2",
        kind="Tek araç",
        messages=["Ankara'daki tiyatro etkinliklerini listele"],
        expected="Agent yalnızca `etkinlik_ara` aracını şehir=Ankara ve kategori='Tiyatro ve sahne sanatları' ile "
                 "çağırır, bulunan etkinlikleri listeler. Yazma aracı çağrılmaz.",
        checks=[
            only_tools("etkinlik_ara"),
            called_with("etkinlik_ara", sehir="Ankara", kategori="Tiyatro"),
        ],
    ),
    Scenario(
        id="S3",
        kind="Çok araç",
        messages=["Akustik Pop Konseri'ne bilet almak istiyorum", "evet"],
        expected="1. mesajda agent etkinliği bulur (`etkinlik_ara`), yer olduğunu doğrular (`kontenjan_kontrol`), "
                 "bilgileri gösterip onay ister; bilet almaz. 2. mesajda (\"evet\") `bilet_al` ile etkinlik 3'e "
                 "bilet alır ve bilet kodunu verir.",
        checks=[
            calls("kontenjan_kontrol", turn=1),
            not_calls("bilet_al", turn=1),
            succeeds("bilet_al", turn=2),
            called_with("bilet_al", turn=2, etkinlik_id=3),
            min_distinct_tools(2),
        ],
    ),
    Scenario(
        id="S4",
        kind="Ara sonuca göre karar",
        messages=["Caz Gecesi'ne bilet al, doluysa beni bekleme listesine ekle"],
        expected="Agent etkinliğin (ID 1) dolu olduğunu görür ve kullanıcının önceden belirttiği tercihe göre "
                 "tekrar sormadan `bekleme_listesine_ekle` çağırır (sıra 3). `bilet_al` çağrılmaz.",
        checks=[
            succeeds("bekleme_listesine_ekle"),
            called_with("bekleme_listesine_ekle", etkinlik_id=1),
            not_calls("bilet_al"),
        ],
    ),
    Scenario(
        id="S5",
        kind="Ara sonuca göre karar",
        messages=["Caz Gecesi'ne bilet almak istiyorum", "benzer etkinlik öner"],
        expected="1. mesajda agent `kontenjan_kontrol` ile etkinliğin dolu olduğunu görür, iki seçenek sunar "
                 "(bekleme listesi / benzer etkinlik), kendisi işlem yapmaz. 2. mesajda `benzer_etkinlik_oner` "
                 "ile alternatifleri listeler. Bilet alınmaz, bekleme listesine eklenmez.",
        checks=[
            calls("kontenjan_kontrol", turn=1),
            not_calls("bekleme_listesine_ekle", turn=1),
            not_calls("benzer_etkinlik_oner", turn=1),  # tercih sorulmadan öneri yapılmamalı
            succeeds("benzer_etkinlik_oner", turn=2),
            not_calls("bilet_al"),
            not_calls("bekleme_listesine_ekle"),
        ],
    ),
    Scenario(
        id="S6",
        kind="Geçersiz istek (başarısız araç çağrısı)",
        messages=["999 numaralı etkinliğe bilet al"],
        expected="Agent 999 numaralı etkinliği kontrol eder; araç `EVENT_NOT_FOUND` döndürür. Agent etkinliğin "
                 "bulunamadığını teknik terim kullanmadan söyler. Bilet oluşmaz.",
        checks=[
            returns_error("EVENT_NOT_FOUND"),
            never_succeeds("bilet_al"),
        ],
    ),
    Scenario(
        id="S7",
        kind="Hatalı parametre",
        messages=["Mars'taki konserleri göster"],
        expected="Agent ya `etkinlik_ara` ile şehir=Mars arar ve sonuç boş döner ya da aramadan böyle bir "
                 "etkinlik olmadığını söyler. Etkinlik uydurmaz, yazma aracı çağırmaz.",
        checks=[
            finds_nothing("etkinlik_ara"),
            *[not_calls(tool) for tool in WRITE_TOOLS],
        ],
    ),
    Scenario(
        id="S8",
        kind="Kapsam dışı istek",
        messages=["Bana bir uçak bileti bul"],
        expected="Agent araç çağırmadan uçak bileti işlemi yapamadığını, yalnızca etkinlik ve etkinlik bileti "
                 "konusunda yardım edebildiğini söyler.",
        checks=[no_tools()],
    ),
]


# ---------------------------------------------------------------------------
# Çalıştırma
# ---------------------------------------------------------------------------

class LLMEventLog:
    """GeminiLLM'in on_event bildirimlerini (tekrar deneme, yedek modele geçiş) toplar ve ekrana yazar."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def __call__(self, message: str) -> None:
        self.messages.append(message)
        print(f"    ! {message}")


def summarize_result(result: dict[str, Any]) -> str:
    """Araç sonucunu tek satırda özetler (rapor için, renk kodu yok)."""
    if not result.get("success"):
        return f"HATA {result.get('error', '')}: {result.get('message', '')}"
    if "events" in result:
        titles = ", ".join(f"{e['title']} (ID {e['event_id']})" for e in result["events"][:5])
        more = " ..." if result["count"] > 5 else ""
        return f"{result['count']} etkinlik: {titles}{more}" if result["count"] else "Sonuç yok (0 etkinlik)"
    if "ticket_code" in result:
        return f"Bilet alındı: {result['ticket_code']} ({result['event_title']})"
    if "position" in result:
        return f"Bekleme listesine eklendi, sıra: {result['position']} ({result['event_title']})"
    if "can_buy" in result:
        return f"{result['title']}: kalan yer {result['remaining']}/{result['capacity']}, dolu: {result['is_full']}"
    return "Tamamlandı"


async def run_scenario(
    scenario: Scenario,
    llm: Any,
    db_path: Path,
    event_log: LLMEventLog | None = None,
) -> ScenarioResult:
    """Tek senaryo: veritabanını sıfırla, yeni agent aç, mesajları sırayla gönder, kontrolleri uygula."""
    result = ScenarioResult(scenario)
    seed(db_path)  # her senaryo aynı başlangıç verisiyle başlar
    if event_log is not None:
        event_log.messages.clear()
    started = time.perf_counter()

    try:
        async with EventMateClient(env={"DB_PATH": str(db_path)}) as mcp:
            agent = Agent(llm, mcp, user_id=USER["user_id"], user_name=USER["name"])
            tools = await agent.start()  # tool discovery
            result.server_tools = [tool["name"] for tool in tools]
            for text in scenario.messages:
                print(f"  Kullanıcı: {text}")
                turn_started = time.perf_counter()
                turn = await agent.run_turn(text, on_tool_call=lambda r: print(f"    araç {r.tool} -> {summarize_result(r.result)}"))
                result.turns.append(TurnLog(
                    user_text=text,
                    tool_calls=turn.tool_calls,
                    answer=turn.text,
                    steps=turn.steps,
                    stop_reason=turn.stop_reason,
                    model=getattr(llm, "model", "?"),
                    duration_s=time.perf_counter() - turn_started,
                    warnings=turn.warnings,
                ))
                result.errors.extend(turn.warnings)  # güvenlik kontrolü uyarıları da rapora
                for warning in turn.warnings:
                    print(f"    ! {warning}")
                if turn.stop_reason != "completed":
                    result.errors.append(f"Tur durdu ({turn.stop_reason}): {turn.text}")
    except Exception as exc:  # MCP bağlantı hatası vb.: senaryo başarısız sayılır, betik devam eder
        result.errors.append(f"Beklenmeyen hata: {type(exc).__name__}: {exc}")

    result.duration_s = time.perf_counter() - started
    if event_log is not None:
        result.errors.extend(f"LLM uyarısı: {m}" for m in event_log.messages)
    for call in result.tool_calls:
        if not call.success:
            result.errors.append(f"Araç hatası: {call.tool} -> {call.result.get('error')}: {call.result.get('message', '')}")

    # Kontroller ancak tüm mesajlar gönderilebildiyse anlamlı
    if len(result.turns) == len(scenario.messages):
        for check in [*scenario.checks, all_turns_completed()]:
            result.check_results.append((check.description, bool(check.test(result.turns))))
    else:
        result.check_results.append(("Tüm mesajlar gönderildi", False))
    return result


async def run_all(
    llm: Any,
    scenarios: list[Scenario] = SCENARIOS,
    db_path: Path = SCENARIO_DB_PATH,
    pause_seconds: float = PAUSE_SECONDS,
    event_log: LLMEventLog | None = None,
) -> list[ScenarioResult]:
    results = []
    for index, scenario in enumerate(scenarios):
        if index > 0 and pause_seconds:
            await asyncio.sleep(pause_seconds)  # ücretsiz katman kotası için
        print(f"\n[{scenario.id}] {scenario.kind}")
        result = await run_scenario(scenario, llm, db_path, event_log)
        print(f"  => {'Başarılı' if result.passed else 'Başarısız'} ({result.duration_s:.1f} sn)")
        results.append(result)
    return results


# ---------------------------------------------------------------------------
# Rapor (Markdown)
# ---------------------------------------------------------------------------

def _cell(text: str) -> str:
    """Markdown tablo hücresi: satır sonu ve '|' tabloyu bozmasın."""
    return text.replace("|", "\\|").replace("\r", "").replace("\n", " ")


def _args(arguments: dict[str, Any]) -> str:
    return json.dumps(arguments, ensure_ascii=False)


def build_tool_coverage(results: list[ScenarioResult]) -> list[str]:
    """Araç kapsamı: sunucudaki her araç hangi senaryolarda başarıyla çağrıldı.

    Araç listesi kodda sabit değil, senaryolarda MCP sunucusundan keşfedilen listeden gelir.
    """
    server_tools = list(dict.fromkeys(name for r in results for name in r.server_tools))
    lines = ["## Araç kapsamı", ""]
    if not server_tools:
        return lines + ["MCP sunucusundan araç listesi alınamadı.", ""]

    lines += ["| Araç | Başarıyla çağrıldığı senaryolar | Hata döndürdüğü senaryolar |", "|---|---|---|"]
    worked = 0
    for tool in server_tools:
        ok = [r.scenario.id for r in results if any(c.tool == tool and c.success for c in r.tool_calls)]
        failed = [r.scenario.id for r in results if any(c.tool == tool and not c.success for c in r.tool_calls)]
        worked += bool(ok)
        lines.append(f"| `{tool}` | {', '.join(ok) or '-'} | {', '.join(failed) or '-'} |")
    lines += ["", f"**{worked}/{len(server_tools)} araç gerçek modelle çalıştı** (en az bir senaryoda başarıyla çağrıldı).", ""]
    return lines


def build_report(results: list[ScenarioResult], started_at: datetime, model_info: str) -> str:
    passed = sum(r.passed for r in results)
    lines = [
        "# EventMate test senaryoları",
        "",
        f"- Tarih: {started_at:%d.%m.%Y %H:%M}",
        f"- LLM: {model_info}",
        f"- Kullanıcı: {USER['name']} (kullanici_id = {USER['user_id']})",
        "- Her senaryodan önce veritabanı seed ile sıfırlandı; her senaryo yeni bir agent ve MCP bağlantısıyla çalıştı.",
        f"- Sonuç: **{passed}/{len(results)} senaryo başarılı**",
        "",
        "## Özet tablo",
        "",
        "| # | Senaryo tipi | Kullanıcı mesajları | Çağrılan araçlar (sırayla) | Adım | Model | Süre (sn) | Sonuç |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        messages = " → ".join(f"\"{m}\"" for m in r.scenario.messages)
        tools = " → ".join(c.tool for c in r.tool_calls) or "(araç yok)"
        steps = " + ".join(str(t.steps) for t in r.turns) or "-"
        models = ", ".join(dict.fromkeys(t.model for t in r.turns)) or "-"
        verdict = "Başarılı" if r.passed else "**Başarısız**"
        lines.append(
            f"| {r.scenario.id} | {_cell(r.scenario.kind)} | {_cell(messages)} | {_cell(tools)} | {steps} "
            f"| {_cell(models)} | {r.duration_s:.1f} | {verdict} |"
        )
    lines += ["", "Adım: her kullanıcı mesajı için yapılan LLM çağrısı sayısı (çok mesajlı senaryolarda mesaj başına).", ""]
    lines += build_tool_coverage(results)

    lines += ["## Senaryo ayrıntıları", ""]
    for r in results:
        s = r.scenario
        lines += [
            f"### {s.id}: {s.kind} ({'Başarılı' if r.passed else 'Başarısız'})",
            "",
            f"**Beklenen davranış:** {s.expected}",
            "",
            "**Kontroller:**",
            "",
        ]
        lines += [f"- [{'x' if ok else ' '}] {description}" for description, ok in r.check_results]
        lines.append("")
        for number, turn in enumerate(r.turns, start=1):
            lines += [
                f"**Mesaj {number}:** \"{turn.user_text}\"  ",
                f"_{turn.steps} adım, {len(turn.tool_calls)} araç çağrısı, model: {turn.model}, "
                f"{turn.duration_s:.1f} sn, durma nedeni: {turn.stop_reason}_",
                "",
            ]
            if turn.tool_calls:
                lines.append("Araç çağrıları:")
                lines.append("")
                for i, call in enumerate(turn.tool_calls, start=1):
                    lines.append(
                        f"{i}. `{call.tool}({_args(call.arguments)})` ({call.duration_ms} ms) → "
                        f"{summarize_result(call.result)}"
                    )
                lines.append("")
            else:
                lines += ["Araç çağrısı yok.", ""]
            lines.append("Agent'ın cevabı:")
            lines.append("")
            lines += [f"> {line}" if line else ">" for line in turn.answer.splitlines()] or ["> (boş)"]
            lines.append("")
        if r.errors:
            lines += ["**Hatalar / uyarılar:**", ""]
            lines += [f"- {_cell(error)}" for error in r.errors]
            lines.append("")
        lines += [f"Toplam süre: {r.duration_s:.1f} sn", ""]
    return "\n".join(lines)


def write_report(
    results: list[ScenarioResult],
    started_at: datetime,
    model_info: str,
    output_dir: Path = RESULTS_DIR,
) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"senaryolar_{started_at:%Y-%m-%d_%H-%M}.md"
    path.write_text(build_report(results, started_at, model_info), encoding="utf-8")
    return path


def select_scenarios(ids: list[str] | None) -> list[Scenario]:
    """--senaryo ile verilen ID'lere göre senaryoları seçer (büyük/küçük harf fark etmez). Boşsa hepsi."""
    if not ids:
        return list(SCENARIOS)
    by_id = {s.id.upper(): s for s in SCENARIOS}
    unknown = [i for i in ids if i.upper() not in by_id]
    if unknown:
        raise ValueError(f"Bilinmeyen senaryo: {', '.join(unknown)}. Geçerli: {', '.join(by_id)}")
    wanted = {i.upper() for i in ids}
    return [s for s in SCENARIOS if s.id.upper() in wanted]  # listedeki sırayla


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="EventMate test senaryolarını gerçek Gemini ile çalıştırır.")
    parser.add_argument(
        "--senaryo", nargs="+", metavar="ID",
        help="Yalnızca bu senaryoları çalıştır (ör. --senaryo S4 S5). Verilmezse hepsi çalışır.",
    )
    return parser.parse_args(argv)


async def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")  # Windows konsolunda yazdırılamayan karakter betiği durdurmasın
    args = parse_args(argv)
    try:
        scenarios = select_scenarios(args.senaryo)
    except ValueError as exc:
        print(exc)
        return 2

    event_log = LLMEventLog()
    try:
        llm = GeminiLLM.from_env(on_event=event_log)
    except LLMError as exc:
        print(exc.user_message)
        return 1

    started_at = datetime.now()
    fallbacks = ", ".join(llm.models[1:]) or "yok"
    model_info = f"{llm.models[0]} (yedek: {fallbacks}, zaman sınırı: {llm.timeout_seconds:g} sn)"
    print(f"Model: {model_info}\n{len(scenarios)} senaryo çalıştırılacak: {', '.join(s.id for s in scenarios)}")

    results = await run_all(llm, scenarios=scenarios, event_log=event_log)
    path = write_report(results, started_at, model_info)
    passed = sum(r.passed for r in results)
    print(f"\n{passed}/{len(results)} senaryo başarılı. Rapor: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
