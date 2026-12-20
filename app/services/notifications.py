"""Системные уведомления владельцу с защитой от дублей."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Optional

from app.config import get_settings
from app.database.models import AlertLog

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


async def _was_sent(
    session: "AsyncSession", key: str, window: timedelta
) -> bool:
    since = datetime.utcnow() - window
    from sqlalchemy import select

    stmt = select(AlertLog.id).where(
        AlertLog.key == key, AlertLog.sent_at >= since
    ).limit(1)
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def notify_owner(
    bot,
    text: str,
    *,
    session: Optional["AsyncSession"] = None,
    key: Optional[str] = None,
    window: Optional[timedelta] = None,
    parse_mode: Optional[str] = None,
    reply_markup=None,
) -> bool:
    """Отправляет уведомление владельцу.

    Если заданы key и window — повторная отправка того же события
    в пределах window подавляется (в том числе после перезапуска,
    т.к. фиксируется в БД).
    """
    settings = get_settings()
    target = settings.notify_target
    if not target:
        return False

    own_session = None
    if session is None and (key is not None):
        from app.database.session import create_session

        own_session = create_session()
        session = own_session
    try:
        if session is not None and key is not None and window is not None:
            if await _was_sent(session, key, window):
                return False
        try:
            kwargs = {"parse_mode": parse_mode}
            if reply_markup is not None:
                kwargs["reply_markup"] = reply_markup
            await bot.send_message(target, text, **kwargs)
        except Exception:  # noqa: BLE001 - уведомление не должно ронять сервис
            logger.exception("Не удалось отправить уведомление владельцу")
            return False
        if session is not None and key is not None:
            session.add(AlertLog(key=key, sent_at=datetime.utcnow()))
            await session.commit()
        return True
    finally:
        if own_session is not None:
            await own_session.close()


async def send_safe(bot, chat_id: int, text: str, **kwargs) -> bool:
    """Отправка сообщения с подавлением ошибок (защита от блокировок бота)."""
    try:
        await bot.send_message(chat_id, text, **kwargs)
        return True
    except Exception:  # noqa: BLE001
        logger.warning("Не удалось отправить сообщение в чат %s", chat_id)
        return False
