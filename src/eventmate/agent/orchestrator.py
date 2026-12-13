"""Agent döngüsü.

Her kullanıcı mesajı için:
  1. LLM'e konuşma geçmişi + MCP'den keşfedilen araçlar verilir.
  2. LLM araç isterse araç MCP üzerinden çağrılır, sonuç geçmişe eklenir ve LLM'e tekrar sorulur.
     Hangi aracın çağrılacağına sabit bir sıra değil, LLM ara sonuçlara bakarak karar verir.
  3. LLM araçsız bir cevap verdiğinde tur biter (termination).
  4. En fazla MAX_STEPS LLM çağrısı yapılır; aşılırsa döngü durdurulur.
  5. Güvenlik kontrolü: LLM'in son cevabı bilet alındığını / bekleme listesine eklendiğini
     söylüyor ama bu turda ilgili araç başarıyla çalışmamışsa, LLM'e bir düzeltme mesajı
     gönderilip bir kez daha denenir (yapılmamış bir işlem yapılmış gibi bildirilmesin).
"""

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from eventmate.agent.llm import LLMError, LLMResponse
from eventmate.agent.prompts import build_system_prompt
from eventmate.agent.state import AgentState, Message, ToolResult
from eventmate.mcp_client.client import EventMateClient, ToolCallRecord

logger = logging.getLogger(__name__)

MAX_STEPS = 8

MAX_STEPS_MESSAGE = (
    "Bu isteği {max_steps} adımda tamamlayamadım. İsteğinizi daha küçük parçalara bölerek tekrar dener misiniz?"
)
EMPTY_ANSWER_MESSAGE = "Bir cevap üretemedim. İsteğinizi farklı bir şekilde ifade eder misiniz?"

# --- Güvenlik kontrolü: araç çağrılmadan "işlem yapıldı" denmesin ---

# Araç adı -> (işlemin adı, "işlem yapıldı" anlamına gelen ifadeler). Yalnızca tamamlanmış
# (geçmiş zaman) ifadeler aranır; "eklenmek ister misiniz", "bilet alınamadı" gibi cümleler eşleşmez.
CLAIM_PATTERNS: dict[str, tuple[str, re.Pattern[str]]] = {
    "bilet_al": (
        "bilet alındığını",
        re.compile(
            r"bilet\w*\s+(?:başarıyla\s+)?(?:satın\s+)?(?:alındı|alınmıştır|aldım|aldık|oluşturuldu|oluşturulmuştur)\b",
            re.IGNORECASE,
        ),
    ),
    "bekleme_listesine_ekle": (
        "bekleme listesine eklendiğini",
        re.compile(
            r"bekleme\s+listesine\s+(?:başarıyla\s+)?"
            r"(?:ekledim|ekledik|eklendiniz|eklendi|eklenmiştir|eklenmiş\s+bulunuyorsunuz|aldım|aldık)\b"
            r"|sıranız\s+(?:başarıyla\s+)?oluşturuldu",
            re.IGNORECASE,
        ),
    ),
}

CORRECTION_PREFIX = "[Sistem kontrolü - bu mesaj kullanıcıdan değil]"
CORRECTION_MESSAGE = (
    CORRECTION_PREFIX + " Son cevabında {claims} söyledin, ama bu turda {tools} aracı başarıyla çalışmadı "
    "(hiç çağrılmadı ya da hata döndürdü). Aracı çağırmadan bir işlemin yapıldığını söyleme. "
    "Kullanıcı bu işlemi istediyse şimdi ilgili aracı çağır; istemediyse ya da araç hata verdiyse "
    "cevabını işlemin yapılmadığını belirterek düzelt."
)
UNVERIFIED_CLAIM_MESSAGE = (
    "Bu işlemi doğrulayamadım: ilgili işlem sistemde gerçekleşmedi. "
    "İsterseniz isteğinizi tekrar yazın, yeniden deneyeyim."
)


def find_unverified_claims(text: str, tool_calls: list[ToolCallRecord]) -> list[str]:
    """Metinde 'yapıldı' denen ama bu turda başarıyla çağrılmamış araçların adlarını döndürür."""
    succeeded = {record.tool for record in tool_calls if record.success}
    return [
        tool
        for tool, (_, pattern) in CLAIM_PATTERNS.items()
        if tool not in succeeded and pattern.search(text or "")
    ]


class LLM(Protocol):
    """Orchestrator'ın LLM'den beklediği arayüz (GeminiLLM ve testlerdeki sahte LLM uyar)."""

    async def generate(
        self, system_prompt: str, messages: list[Message], tools: list[dict[str, Any]]
    ) -> LLMResponse: ...


@dataclass
class TurnResult:
    """Bir kullanıcı mesajının sonucu."""

    text: str
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    steps: int = 0
    stop_reason: Literal["completed", "max_steps", "llm_error", "unverified_claim"] = "completed"
    warnings: list[str] = field(default_factory=list)  # güvenlik kontrolü uyarıları


ToolCallCallback = Callable[[ToolCallRecord], Awaitable[None] | None]


class Agent:
    def __init__(
        self,
        llm: LLM,
        mcp: EventMateClient,
        user_id: int,
        user_name: str,
        max_steps: int = MAX_STEPS,
    ) -> None:
        self.llm = llm
        self.mcp = mcp
        self.max_steps = max_steps
        self.state = AgentState(user_id=user_id, user_name=user_name)
        self.tools: list[dict[str, Any]] = []

    async def start(self) -> list[dict[str, Any]]:
        """Tool discovery: araçlar MCP sunucusundan alınır."""
        self.tools = await self.mcp.list_tools()
        return self.tools

    async def run_turn(self, user_text: str, on_tool_call: ToolCallCallback | None = None) -> TurnResult:
        """Kullanıcı mesajını işler; LLM araçsız cevap verene kadar döngü sürer."""
        if not self.tools:
            await self.start()
        state = self.state
        state.start_turn(user_text)
        system_prompt = build_system_prompt(state.user_id, state.user_name)
        corrected = False  # bu turda düzeltme mesajı gönderildi mi (en fazla bir kez)

        while state.step_count < self.max_steps:
            state.step_count += 1

            # 1) LLM'e sor
            try:
                response = await self.llm.generate(system_prompt, state.messages, self.tools)
            except LLMError as exc:
                return self._finish(exc.user_message, "llm_error")

            state.messages.append(
                Message(role="model", text=response.text, tool_calls=response.tool_calls, raw=response.raw)
            )

            # 2) Araç istemediyse görev bitti; önce cevabın araç sonuçlarıyla tutarlı olduğu kontrol edilir
            if not response.tool_calls:
                unverified = find_unverified_claims(response.text or "", state.turn_tool_calls)
                if not unverified:
                    return self._finish(response.text or EMPTY_ANSWER_MESSAGE, "completed", record=False)

                claims = " ve ".join(CLAIM_PATTERNS[tool][0] for tool in unverified)
                tools = ", ".join(unverified)
                if not corrected:
                    # LLM'e düzeltme mesajı gönder ve bir kez daha dene
                    corrected = True
                    self._warn(f"Güvenlik kontrolü: LLM {claims} söyledi ama bu turda {tools} başarıyla "
                               "çağrılmadı; düzeltme mesajı gönderildi.")
                    state.messages.append(
                        Message(role="user", text=CORRECTION_MESSAGE.format(claims=claims, tools=tools))
                    )
                    continue
                # Düzeltmeden sonra da aynı iddia: yanlış cevap kullanıcıya gösterilmez
                self._warn(f"Güvenlik kontrolü: düzeltmeden sonra da {claims} söyledi; cevap gösterilmedi.")
                state.messages.pop()
                return self._finish(UNVERIFIED_CLAIM_MESSAGE, "unverified_claim")

            # 3) İstenen araçları MCP üzerinden çağır, sonuçları LLM'e geri vermek üzere geçmişe ekle
            results = []
            for call in response.tool_calls:
                result = await self.mcp.call_tool(call.name, call.arguments)
                record = self.mcp.call_log[-1]
                state.turn_tool_calls.append(record)
                if on_tool_call is not None:
                    maybe_awaitable = on_tool_call(record)
                    if maybe_awaitable is not None:
                        await maybe_awaitable
                results.append(ToolResult(name=call.name, result=result, id=call.id))
            state.messages.append(Message(role="tool", tool_results=results))

        # Adım sınırı aşıldı
        return self._finish(MAX_STEPS_MESSAGE.format(max_steps=self.max_steps), "max_steps")

    def _warn(self, message: str) -> None:
        logger.info(message)  # warning olsa yapılandırılmamış logging bunu ekrana da basardı
        self.state.turn_warnings.append(message)

    def _finish(self, text: str, reason: str, record: bool = True) -> TurnResult:
        # Döngü LLM cevabı olmadan bittiyse (hata/adım sınırı), geçmiş tutarlı kalsın diye
        # kullanıcıya gösterilen mesaj model cevabı olarak eklenir.
        if record:
            self.state.messages.append(Message(role="model", text=text))
        return TurnResult(
            text=text,
            tool_calls=list(self.state.turn_tool_calls),
            steps=self.state.step_count,
            stop_reason=reason,
            warnings=list(self.state.turn_warnings),
        )
