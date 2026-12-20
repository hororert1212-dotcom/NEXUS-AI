"""Базовые типы и абстракция AI-провайдера."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional, Union


class ProviderErrorKind(str, Enum):
    AUTH = "auth"                # неверный/отсутствующий ключ
    TIMEOUT = "timeout"          # таймаут запроса
    CANCELLED = "cancelled"      # пользователь остановил запрос
    RATE_LIMIT = "rate_limit"    # слишком много запросов
    QUOTA = "quota"              # исчерпана квота/баланс провайдера
    UNAVAILABLE = "unavailable"  # провайдер недоступен
    BAD_REQUEST = "bad_request"  # запрос отклонён провайдером
    UNKNOWN = "unknown"


# Дружелюбные сообщения пользователю (секреты не раскрываем)
USER_MESSAGES: dict[ProviderErrorKind, str] = {
    ProviderErrorKind.AUTH: (
        "🔑 Нейросеть не приняла запрос: проблема с ключом API провайдера. "
        "Сообщите администратору."
    ),
    ProviderErrorKind.TIMEOUT: (
        "⏱ Модель не ответила вовремя (таймаут). "
        "Попробуйте ещё раз или выберите другую модель."
    ),
    ProviderErrorKind.CANCELLED: (
        "⏹ Запрос остановлен. Резерв текущего запроса возвращён; провайдер может учесть уже выполненную работу."
    ),
    ProviderErrorKind.RATE_LIMIT: (
        "🚦 Провайдер временно ограничивает частоту запросов. "
        "Подождите немного и повторите."
    ),
    ProviderErrorKind.QUOTA: (
        "🪫 У провайдера закончилась квота или баланс. "
        "Обратитесь к администратору."
    ),
    ProviderErrorKind.UNAVAILABLE: (
        "🔌 Нейросеть временно недоступна. "
        "Попробуйте позже или выберите другую модель."
    ),
    ProviderErrorKind.BAD_REQUEST: (
        "🚫 Провайдер отклонил запрос. Попробуйте переформулировать."
    ),
    ProviderErrorKind.UNKNOWN: (
        "❓ Произошла ошибка при обращении к нейросети. "
        "Попробуйте ещё раз."
    ),
}


class ProviderError(Exception):
    """Ошибка провайдера с классификацией и пользовательским текстом."""

    def __init__(
        self,
        kind: ProviderErrorKind,
        detail: str = "",
        status_code: Optional[int] = None,
    ):
        self.kind = kind
        self.detail = (detail or "")[:500]
        self.status_code = status_code
        self.user_message = USER_MESSAGES.get(kind, USER_MESSAGES[ProviderErrorKind.UNKNOWN])
        if kind is ProviderErrorKind.BAD_REQUEST and detail:
            self.user_message = f"🚫 Провайдер отклонил запрос: {self.detail[:200]}"
        super().__init__(f"{kind}: {self.detail}")


@dataclass
class ContentPart:
    """Универсальная часть сообщения (адаптеры преобразуют в формат API)."""

    type: str  # "text" | "image"
    text: Optional[str] = None
    data: Optional[str] = None   # base64 для изображений
    mime: Optional[str] = None


@dataclass
class ChatMessage:
    role: str  # system | user | assistant
    content: Union[str, list[ContentPart]]


@dataclass
class Usage:
    tokens_in: int = 0
    tokens_out: int = 0
    reasoning_tokens: int = 0


@dataclass
class ChatResult:
    text: str
    usage: Usage
    model_raw: str = ""
    latency_ms: float = 0.0
    finish_reason: Optional[str] = None


@dataclass
class HealthResult:
    ok: bool
    error: str = ""
    models: list[str] = field(default_factory=list)


class BaseProvider(ABC):
    """Абстрактный AI-провайдер."""

    kind: str = "base"

    def __init__(self, base_url: str, api_key: Optional[str], timeout: float = 60.0):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    @abstractmethod
    async def chat(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        max_tokens: int = 2048,
        timeout: Optional[float] = None,
    ) -> ChatResult:
        """Один запрос к модели."""

    @abstractmethod
    async def list_models(self) -> list[str]:
        """Список доступных моделей провайдера."""

    async def healthcheck(self) -> HealthResult:
        """Проверка подключения: ключ принимается, список моделей доступен."""
        try:
            models = await self.list_models()
            return HealthResult(ok=True, models=models)
        except ProviderError as exc:
            return HealthResult(ok=False, error=f"{exc.kind.value}: {exc.detail}")
        except Exception as exc:  # noqa: BLE001
            return HealthResult(ok=False, error=str(exc)[:200])

    def close(self) -> None:
        """Закрытие HTTP-клиента (переопределяется при необходимости)."""
