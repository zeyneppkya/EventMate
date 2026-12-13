"""EventMate terminal arayüzü.

Çalıştırma:
    python -m eventmate.main
"""

import asyncio
import json
from typing import Any

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table

from eventmate.agent.llm import GeminiLLM, LLMError
from eventmate.agent.orchestrator import Agent
from eventmate.database.seed import DEMO_USERS
from eventmate.mcp_client.client import EventMateClient, ToolCallRecord

EXIT_WORDS = {"çıkış", "cikis"}

console = Console()


def summarize_result(result: dict[str, Any]) -> str:
    """Araç sonucunu tek satırda özetler (demoda 'araç ne döndürdü' görünsün diye)."""
    if not result.get("success"):
        return f"[red]HATA {result.get('error', '')}[/red]: {result.get('message', '')}"
    if "events" in result:
        titles = ", ".join(f"{e['title']} (ID {e['event_id']})" for e in result["events"][:3])
        more = " ..." if result["count"] > 3 else ""
        return f"{result['count']} etkinlik: {titles}{more}" if result["count"] else "Sonuç yok"
    if "ticket_code" in result:
        return f"Bilet alındı: {result['ticket_code']} ({result['event_title']})"
    if "position" in result:
        return f"Bekleme listesine eklendi, sıra: {result['position']} ({result['event_title']})"
    if "can_buy" in result:
        return f"{result['title']}: kalan yer {result['remaining']} / {result['capacity']} - {result['message']}"
    return "Tamamlandı"


def short_description(description: str) -> str:
    """Araç açıklamasının (docstring) ilk paragrafı: araç listesinde kısa açıklama olarak gösterilir."""
    return " ".join(description.strip().split("\n\n")[0].split())


def greeting(user_name: str) -> str:
    """Sohbet açılışındaki sade karşılama (araç adları geçmez)."""
    return f"Merhaba {user_name.split()[0]}! Etkinlik bulma ve bilet alma konusunda yardımcı olabilirim."


def show_tools(tools: list[dict[str, Any]]) -> None:
    """MCP sunucusundan keşfedilen araçları gösterir (liste sunucudan gelir, sabit değil)."""
    table = Table(title=f"MCP sunucusundan keşfedilen araçlar ({len(tools)})", title_justify="left")
    table.add_column("Araç", style="cyan", no_wrap=True)
    table.add_column("Açıklama")
    for tool in tools:
        table.add_row(tool["name"], short_description(tool["description"]))
    console.print(table)


def show_tool_call(record: ToolCallRecord) -> None:
    """Her araç çağrısını anında gösterir: araç adı, argümanlar, sonuç özeti, süre."""
    args = json.dumps(record.arguments, ensure_ascii=False)
    console.print(f"  [bold cyan]araç[/bold cyan] {record.tool}({args})  [dim]{record.duration_ms} ms[/dim]")
    console.print(f"    -> {summarize_result(record.result)}")


def choose_user() -> dict[str, Any]:
    table = Table(title="Demo kullanıcıları")
    table.add_column("ID", justify="right")
    table.add_column("Ad")
    for user in DEMO_USERS:
        table.add_row(str(user["user_id"]), user["name"])
    console.print(table)
    choice = Prompt.ask("Kullanıcı ID", choices=[str(u["user_id"]) for u in DEMO_USERS], default="1")
    return next(u for u in DEMO_USERS if str(u["user_id"]) == choice)


def show_llm_event(message: str) -> None:
    """Gemini tekrar denemesi / yedek modele geçiş gibi olayları anında gösterir (sessiz bekleme olmasın)."""
    console.print(f"  [yellow]! {message}[/yellow]")


async def chat() -> None:
    try:
        llm = GeminiLLM.from_env(on_event=show_llm_event)
    except LLMError as exc:
        console.print(f"[red]{exc.user_message}[/red]")
        return

    console.print(Panel("EventMate: etkinlik arama ve bilet asistanı", style="bold"))
    user = choose_user()

    async with EventMateClient() as mcp:
        agent = Agent(llm, mcp, user_id=user["user_id"], user_name=user["name"])
        tools = await agent.start()
        fallbacks = ", ".join(llm.models[1:]) or "yok"
        console.print(f"[dim]Model: {llm.model} (yedek: {fallbacks}, zaman sınırı: {llm.timeout_seconds:g} sn)[/dim]")
        show_tools(tools)
        console.print(f"\n{greeting(user['name'])} Çıkmak için [bold]çıkış[/bold] yazın.\n")

        while True:
            text = (await asyncio.to_thread(console.input, "[bold green]Siz[/bold green]: ")).strip()
            if not text:
                continue
            if text.lower() in EXIT_WORDS:
                console.print("Görüşmek üzere!")
                break

            with console.status("Düşünüyorum..."):
                result = await agent.run_turn(text, on_tool_call=show_tool_call)
            for warning in result.warnings:  # güvenlik kontrolü uyarıları
                show_llm_event(warning)

            footer = f"{result.steps} adım, {len(result.tool_calls)} araç çağrısı, model: {llm.model}"
            if result.stop_reason != "completed":
                footer += f", durma nedeni: {result.stop_reason}"
            console.print(Panel(Markdown(result.text), title="EventMate", subtitle=footer, border_style="blue"))


def main() -> None:
    try:
        asyncio.run(chat())
    except (KeyboardInterrupt, EOFError):
        console.print("\nGörüşmek üzere!")


if __name__ == "__main__":
    main()
