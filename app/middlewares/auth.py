"""Middleware аутентификации: регистрация, права, блокировки, сессия.

Открывает сессию БД на каждое обновление, регистрирует нового
пользователя, проверяет блокировку и подставляет user/session/settings
в контекст хендлера. Проверка прав выполняется на серверной стороне.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, PreCheckoutQuery, TelegramObject

from app.config import get_settings
from app.core.permissions import Role
from app.database.repositories import users as users_repo
from app.database.session import create_session

logger = logging.getLogger(__name__)


class AuthMiddleware(BaseMiddleware):
    """Регистрация пользователей и управление сессией."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        tg_user = getattr(event, "from_user", None)
        if tg_user is None or getattr(tg_user, "is_bot", False):
            return await handler(event, data)

        settings = get_settings()
        session = create_session()
        try:
            user, created = await users_repo.get_or_create_user(session, tg_user)
            if created:
                from app.services.welcome_bonus import grant
                await grant(session, user.telegram_id)

            # Владелец по OWNER_ID всегда получает роль owner
            if settings.owner_id and tg_user.id == settings.owner_id:
                if user.role != Role.OWNER.value:
                    user.role = Role.OWNER.value

            # Проверка блокировки
            if (user.blocked_until is not None and user.blocked_until > datetime.utcnow()
                and not (isinstance(event, Message) and event.successful_payment is not None)):
                until = user.blocked_until.strftime("%d.%m.%Y %H:%M")
                text = (
                    f"⛔ Вы заблокированы до {until} UTC."
                )
                if user.block_reason:
                    text += f"\nПричина: {user.block_reason}"
                text += "\nОбжаловать можно через «🛟 Поддержка»."
                await self._answer(event, text)
                await session.commit()
                return None

            data["user"] = user
            data["session"] = session
            data["settings"] = settings
            data["user_created"] = created

            try:
                result = await handler(event, data)
                await session.commit()
                return result
            except Exception:
                await session.rollback()
                raise
        finally:
            await session.close()

    @staticmethod
    async def _answer(event: TelegramObject, text: str) -> None:
        try:
            if isinstance(event, CallbackQuery):
                await event.answer(text, show_alert=True)
            elif isinstance(event, Message):
                await event.answer(text)
            elif isinstance(event, PreCheckoutQuery):
                await event.answer(ok=False, error_message=text[:200])
        except Exception:  # noqa: BLE001
            logger.warning("Не удалось ответить на событие блокировки")
