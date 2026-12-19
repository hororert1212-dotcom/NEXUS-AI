"""Создание и доступ к экземпляру Bot."""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

if TYPE_CHECKING:  # pragma: no cover
    from app.config import Settings

_bot: Optional[Bot] = None


def create_bot(settings: "Settings") -> Bot:
    """Создаёт экземпляр Bot (parse_mode по умолчанию не задаём —
    разметка обрабатывается вручную для надёжной отправки)."""
    global _bot
    if not settings.bot_token or "PUT_YOUR" in settings.bot_token:
        raise RuntimeError(
            "BOT_TOKEN не задан. Получите токен у @BotFather и заполните файл .env"
        )
    _bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=None),
    )
    return _bot


def get_bot() -> Bot:
    """Возвращает созданный экземпляр Bot."""
    if _bot is None:
        raise RuntimeError("Bot ещё не создан — вызовите create_bot() при старте")
    return _bot


def set_bot(bot: Bot) -> None:
    """Устанавливает экземпляр Bot (для тестов)."""
    global _bot
    _bot = bot


def parse_mode_html() -> str:
    """Режим разметки для безопасной отправки HTML."""
    return ParseMode.HTML
