"""Ограничение частоты запросов (анти-спам)."""

from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject


class ThrottleMiddleware(BaseMiddleware):
    """Token-bucket на пользователя: не чаще N сообщений в минуту."""

    def __init__(self, per_minute: int = 30):
        self.per_minute = max(1, per_minute)
        self._hits: dict[int, deque[float]] = defaultdict(deque)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        if not isinstance(event, Message):
            return await handler(event, data)
        # Уведомления об уже списанных Stars нельзя отбрасывать антиспамом.
        if event.successful_payment is not None:
            return await handler(event, data)
        tg_user = event.from_user
        if tg_user is None:
            return await handler(event, data)

        now = time.monotonic()
        bucket = self._hits[tg_user.id]
        while bucket and now - bucket[0] > 60.0:
            bucket.popleft()
        if len(bucket) >= self.per_minute:
            try:
                await event.answer("⏳ Слишком много сообщений. Подождите минуту.")
            except Exception:  # noqa: BLE001
                pass
            return None
        bucket.append(now)
        return await handler(event, data)
