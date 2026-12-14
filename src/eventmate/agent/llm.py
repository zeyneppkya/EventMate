"""Gemini bağdaştırıcısı (Google Gen AI SDK).

Orchestrator yalnızca generate(system_prompt, messages, tools) arayüzünü bilir.
Bu dosya:
- MCP'den gelen JSON Schema'yı Gemini'nin kabul ettiği biçime dönüştürür,
- konuşma geçmişini Gemini Content'lerine çevirir,
- her isteğe zaman sınırı koyar (LLM_TIMEOUT),
- zaman aşımı / 429 / 5xx / ağ hatalarında kısa bekleyip tekrar dener,
- olmazsa yedek modellere (LLM_FALLBACK_MODELS) sırayla geçer.
"""

import asyncio
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx2
from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

from eventmate.agent.state import Message, ToolCall
from eventmate.database.connection import PROJECT_ROOT

logger = logging.getLogger(__name__)

# .env'de tanımlı değilse (ya da boşsa) kullanılan varsayılanlar; .env.example ile aynı
DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_FALLBACK_MODELS = ["gemini-3.8-flash", "gemini-3.6-flash"]
DEFAULT_TIMEOUT = 15.0  # saniye

# Gemini'nin parametre şemasında kullanacağımız alanlar (OpenAPI alt kümesi)
_KEPT_KEYS = {"type", "description", "enum", "format", "minimum", "maximum", "items", "properties", "required"}

# Ağ hataları: bağlantı kurulamadı, zaman aşımı vb. (genai bu ortamda httpx2 kullanıyor)
_NETWORK_ERRORS = (httpx2.RequestError, OSError, asyncio.TimeoutError)


class LLMError(Exception):
    """LLM'e ulaşılamadı; user_message kullanıcıya gösterilecek açıklamadır."""

    def __init__(self, user_message: str):
        super().__init__(user_message)
        self.user_message = user_message


@dataclass
class LLMResponse:
    """LLM'in tek bir cevabı: metin ve/veya araç çağrıları."""

    text: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: Any = None  # geçmişe aynen eklenecek ham içerik


# --- Şema dönüşümü ---

def to_gemini_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """MCP (JSON Schema) parametre şemasını Gemini'nin desteklediği biçime çevirir.

    - anyOf: [{type: X}, {type: null}]  ->  {type: X, nullable: true}
    - type: [X, "null"]                 ->  {type: X, nullable: true}
    - default değeri açıklamanın sonuna yazılır, alan silinir
    - title, additionalProperties gibi gereksiz alanlar atılır
    """
    schema = dict(schema)
    nullable = False

    # anyOf içindeki null seçeneğini nullable'a çevir
    if "anyOf" in schema:
        options = schema.pop("anyOf")
        non_null = [o for o in options if o.get("type") != "null"]
        nullable = len(non_null) < len(options)
        if non_null:
            # Birden fazla gerçek tip varsa ilki kullanılır (araçlarımızda böyle bir durum yok)
            schema = {**non_null[0], **schema}

    # type: ["string", "null"] biçimi
    if isinstance(schema.get("type"), list):
        types_ = [t for t in schema["type"] if t != "null"]
        nullable = nullable or len(types_) < len(schema["type"])
        schema["type"] = types_[0] if types_ else "string"

    description = schema.get("description", "")
    if "default" in schema and schema["default"] is not None:
        description = f"{description} (Varsayılan: {schema['default']})".strip()

    result: dict[str, Any] = {k: v for k, v in schema.items() if k in _KEPT_KEYS}
    if description:
        result["description"] = description
    if nullable:
        result["nullable"] = True
    if "properties" in result:
        result["properties"] = {name: to_gemini_schema(sub) for name, sub in result["properties"].items()}
    if "items" in result and isinstance(result["items"], dict):
        result["items"] = to_gemini_schema(result["items"])
    return result


def build_gemini_tool(mcp_tools: list[dict[str, Any]]) -> types.Tool:
    """MCP client'ın list_tools() çıktısından Gemini Tool nesnesi üretir (araçlar kodda sabit değil)."""
    return types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name=tool["name"],
                description=tool["description"],
                parameters=types.Schema.model_validate(to_gemini_schema(tool["parameters"])),
            )
            for tool in mcp_tools
        ]
    )


# --- Geçmiş dönüşümü ---

def to_gemini_contents(messages: list[Message]) -> list[types.Content]:
    contents = []
    for msg in messages:
        if msg.role == "user":
            contents.append(types.Content(role="user", parts=[types.Part.from_text(text=msg.text or "")]))
        elif msg.role == "model":
            if msg.raw is not None:
                # Gemini'nin kendi cevabı aynen geri gönderilir (thought signature'lar korunur)
                contents.append(msg.raw)
            else:
                parts = [types.Part.from_text(text=msg.text)] if msg.text else []
                parts += [
                    types.Part(function_call=types.FunctionCall(name=c.name, args=c.arguments, id=c.id))
                    for c in msg.tool_calls
                ]
                contents.append(types.Content(role="model", parts=parts))
        elif msg.role == "tool":
            # Araç sonuçları kullanıcı rolüyle, function_response parçaları olarak gönderilir
            contents.append(
                types.Content(
                    role="user",
                    parts=[
                        types.Part.from_function_response(name=r.name, response=r.result, id=r.id)
                        for r in msg.tool_results
                    ],
                )
            )
    return contents


def parse_response(response: types.GenerateContentResponse) -> LLMResponse:
    """Gemini cevabından metni ve araç çağrılarını çıkarır."""
    candidate = response.candidates[0] if response.candidates else None
    content = candidate.content if candidate else None
    parts = (content.parts or []) if content else []

    # 'thought' parçaları modelin iç düşünceleridir, kullanıcıya gösterilmez
    text = "".join(p.text for p in parts if p.text and not p.thought).strip() or None
    tool_calls = [
        ToolCall(name=p.function_call.name, arguments=dict(p.function_call.args or {}), id=p.function_call.id)
        for p in parts
        if p.function_call is not None
    ]
    return LLMResponse(text=text, tool_calls=tool_calls, raw=content)


# --- Gemini istemcisi ---

class _RetryableFailure(Exception):
    """Tekrar denenebilir hata: zaman aşımı, 429, 5xx veya ağ hatası."""

    def __init__(self, reason: str, user_message: str):
        super().__init__(reason)
        self.reason = reason  # olay bildiriminde gösterilecek kısa neden
        self.user_message = user_message  # tüm denemeler biterse kullanıcıya gösterilecek mesaj


class GeminiLLM:
    """Gemini istemcisi: zaman sınırı, tekrar deneme ve yedek modele geçiş.

    Her model için en fazla (1 + max_retries) deneme yapılır. Tekrar denenebilir
    hatalar (zaman aşımı, 429, 5xx, ağ) bitince sıradaki yedek modele geçilir.
    Yedek model başarılı olursa oturumun geri kalanında o modelle devam edilir.
    """

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        fallback_models: list[str] | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT,
        max_retries: int = 1,
        retry_delay: float = 2.0,
        on_event: Callable[[str], None] | None = None,
    ) -> None:
        # Ana model + yedekler (tekrarlar atılır, sıra korunur)
        self.models = list(dict.fromkeys([model, *(fallback_models or [])]))
        self.timeout_seconds = timeout_seconds  # tek bir Gemini isteği için üst sınır
        self.max_retries = max_retries  # her model için ilk denemeye ek tekrar sayısı
        self.retry_delay = retry_delay
        self.on_event = on_event  # arayüze "tekrar deneniyor" gibi bildirimler için
        self._active = 0  # şu an kullanılan modelin self.models içindeki sırası
        self._client = genai.Client(api_key=api_key)

    @property
    def model(self) -> str:
        """Şu an kullanılan model."""
        return self.models[self._active]

    @classmethod
    def from_env(cls, on_event: Callable[[str], None] | None = None) -> "GeminiLLM":
        """Ayarları .env dosyasından okur: LLM_API_KEY, LLM_MODEL, LLM_FALLBACK_MODELS, LLM_TIMEOUT."""
        load_dotenv(PROJECT_ROOT / ".env")
        api_key = os.getenv("LLM_API_KEY")
        if not api_key:
            raise LLMError("LLM_API_KEY tanımlı değil. .env dosyasına Gemini API anahtarınızı ekleyin.")

        fallback_text = os.getenv("LLM_FALLBACK_MODELS") or ",".join(DEFAULT_FALLBACK_MODELS)
        fallbacks = [m.strip() for m in fallback_text.split(",") if m.strip()]

        timeout_text = os.getenv("LLM_TIMEOUT") or str(DEFAULT_TIMEOUT)
        try:
            timeout = float(timeout_text)
        except ValueError:
            timeout = 0
        if timeout <= 0:
            raise LLMError(f"LLM_TIMEOUT geçersiz: '{timeout_text}'. Saniye cinsinden pozitif bir sayı olmalı (ör. 15).")

        return cls(
            api_key=api_key,
            model=os.getenv("LLM_MODEL") or DEFAULT_MODEL,
            fallback_models=fallbacks,
            timeout_seconds=timeout,
            on_event=on_event,
        )

    def _notify(self, message: str) -> None:
        logger.info(message)  # warning olsaydı yapılandırılmamış logging bunu ekrana ikinci kez basardı
        if self.on_event is not None:
            self.on_event(message)

    async def generate(
        self, system_prompt: str, messages: list[Message], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            tools=[build_gemini_tool(tools)] if tools else None,
            # Araçları SDK değil, bizim agent döngümüz MCP üzerinden çağırır
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        contents = to_gemini_contents(messages)

        failure: _RetryableFailure | None = None
        for index in range(self._active, len(self.models)):
            model = self.models[index]
            for attempt in range(self.max_retries + 1):
                try:
                    response = await self._request(model, contents, config)
                    if index != self._active:
                        self._active = index  # yedek model çalıştı: oturum boyunca onunla devam
                        self._notify(f"Bu oturumda {model} modeliyle devam ediliyor.")
                    return parse_response(response)
                except _RetryableFailure as exc:
                    failure = exc
                if attempt < self.max_retries:
                    self._notify(
                        f"Gemini ({model}) {failure.reason}; tekrar deneniyor "
                        f"({attempt + 2}/{self.max_retries + 1})..."
                    )
                    # Her denemede bekleme süresi artar: 2 sn, 4 sn ...
                    await asyncio.sleep(self.retry_delay * (attempt + 1))

            # Bu modelin denemeleri bitti: varsa sıradaki yedek modele geç
            if index + 1 < len(self.models):
                self._notify(f"Gemini ({model}) {failure.reason}. Yedek modele geçiliyor: {self.models[index + 1]}")

        message = failure.user_message
        if len(self.models) > 1:
            message += " Yedek modeller de denendi."
        raise LLMError(message)

    async def _request(self, model: str, contents, config) -> types.GenerateContentResponse:
        """Tek bir Gemini isteği. Tekrar denenebilir hatalar _RetryableFailure'a çevrilir."""
        try:
            # wait_for: Gemini cevap vermezse istek iptal edilir, program takılı kalmaz
            return await asyncio.wait_for(
                self._client.aio.models.generate_content(model=model, contents=contents, config=config),
                timeout=self.timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise _RetryableFailure(
                f"{self.timeout_seconds:g} saniye içinde yanıt vermedi",
                f"Gemini {self.timeout_seconds:g} saniye içinde yanıt vermedi. Biraz sonra tekrar deneyin.",
            ) from exc
        except errors.APIError as exc:
            if exc.code == 429 or exc.code >= 500:
                raise _RetryableFailure(f"{exc.code} hatası verdi", _api_error_message(exc)) from exc
            raise LLMError(_api_error_message(exc)) from exc  # 400/401/403/404: tekrar denemenin anlamı yok
        except _NETWORK_ERRORS as exc:
            raise _RetryableFailure(
                "bağlantı hatası verdi",
                "Gemini'ye bağlanılamadı. İnternet bağlantınızı kontrol edip tekrar deneyin.",
            ) from exc


def _api_error_message(exc: errors.APIError) -> str:
    """Gemini API hatasını kullanıcıya anlaşılır bir mesaja çevirir."""
    if exc.code == 429:
        return "Gemini kullanım kotası şu an dolu (çok fazla istek). Biraz bekleyip tekrar deneyin."
    if exc.code in (401, 403) or (exc.code == 400 and "API key" in str(exc)):
        return "Gemini API anahtarı geçersiz ya da yetkisiz. .env dosyasındaki LLM_API_KEY değerini kontrol edin."
    if exc.code == 404:
        return "Gemini modeli bulunamadı. .env dosyasındaki LLM_MODEL değerini kontrol edin."
    if exc.code >= 500:
        return "Gemini servisi şu an yanıt vermiyor. Biraz sonra tekrar deneyin."
    return f"Gemini isteği başarısız oldu (kod {exc.code})."
