"""Agent durumu (state management).

Konuşma geçmişi sağlayıcıdan bağımsız Message nesneleriyle tutulur; Gemini'ye
özgü dönüşüm agent/llm.py içinde yapılır. Böylece testlerde sahte LLM kullanılabilir.
"""

from dataclasses import dataclass, field
from typing import Any, Literal

from eventmate.mcp_client.client import ToolCallRecord


@dataclass
class ToolCall:
    """LLM'in istediği bir araç çağrısı."""

    name: str
    arguments: dict[str, Any]
    id: str | None = None  # Gemini'nin verdiği çağrı kimliği (varsa sonuçla eşleştirmek için)


@dataclass
class ToolResult:
    """Bir araç çağrısının LLM'e geri verilecek sonucu."""

    name: str
    result: dict[str, Any]
    id: str | None = None


@dataclass
class Message:
    """Konuşma geçmişindeki tek bir kayıt.

    role="user"  : kullanıcının yazdığı metin
    role="model" : LLM cevabı (metin ve/veya araç çağrıları)
    role="tool"  : araç sonuçları (LLM'e geri verilir)
    """

    role: Literal["user", "model", "tool"]
    text: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)
    raw: Any = None  # LLM'in ham cevabı (Gemini'de thought signature'ları korumak için aynen geri gönderilir)


@dataclass
class AgentState:
    """Tüm konuşma boyunca tutulan durum."""

    user_id: int
    user_name: str
    messages: list[Message] = field(default_factory=list)  # konuşma geçmişi (tüm turlar)
    turn_tool_calls: list[ToolCallRecord] = field(default_factory=list)  # yalnızca bu turdaki araç çağrıları
    step_count: int = 0  # bu turda yapılan LLM çağrısı sayısı
    turn_warnings: list[str] = field(default_factory=list)  # bu turdaki güvenlik kontrolü uyarıları

    def start_turn(self, user_text: str) -> None:
        """Yeni kullanıcı mesajı: turluk sayaçlar sıfırlanır, geçmiş korunur."""
        self.turn_tool_calls = []
        self.turn_warnings = []
        self.step_count = 0
        self.messages.append(Message(role="user", text=user_text))
