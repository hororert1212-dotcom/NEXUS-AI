"""Мониторинг системы: реальные показатели, авто-обновление."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Optional

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.config import Settings
from app.core.permissions import Permission
from app.database.models import User
from app.keyboards.admin import back_to_dashboard, monitoring_kb
from app.admin.common import admin_edit, ensure_admin

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="admin_monitoring")


def _fmt_uptime(seconds: float) -> str:
    seconds = int(seconds)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    parts = []
    if days:
        parts.append(f"{days} д")
    if hours:
        parts.append(f"{hours} ч")
    parts.append(f"{minutes} мин")
    return " ".join(parts)


def _nd(value) -> str:  # noqa: ANN001
    """Нет данных -> честная надпись."""
    return "Нет данных" if value is None else str(value)


async def monitoring_text(session: "AsyncSession") -> str:
    from app.services import monitoring as mon

    data = await mon.full_monitoring(session)
    proc = data["process"]
    users = data["users"]
    req = data["requests"]
    lat = data["latency"]
    queue = data["queue"]
    gpu = data["gpu"]

    gpu_line = "Нет данных"
    if gpu:
        gpu_line = (
            f"{gpu['name']} · {gpu['util_percent']:.0f}% · "
            f"{gpu['mem_used_mb']}/{gpu['mem_total_mb']} МБ · {gpu['temp_c']:.0f}°C"
        )

    lines = [
        "📊 <b>Мониторинг системы</b>",
        "",
        "<b>Состояние</b>",
        f"🟢 Работает: {_fmt_uptime(proc['uptime_s'])}",
        f"🕒 Запуск: {proc['last_start']:%d.%m.%Y %H:%M} UTC",
        f"📡 Задержка Telegram API: {_nd(proc['telegram_latency_ms'])} мс",
        f"🗄 Задержка БД: {_nd(data['db_latency_ms'])} мс",
        "",
        "<b>Пользователи</b>",
        f"Всего: {users['total']}",
        f"Активны 5 мин: {users['active_5m']} · 30 мин: {users['active_30m']}",
        f"За 24 ч: {users['active_24h']} · за 7 дн: {users['active_7d']}",
        f"Новых сегодня: {users['new_today']}",
        "",
        "<b>Нагрузка</b>",
        f"CPU: {proc['cpu_percent']:.1f}% · RAM: {proc['ram_percent']:.1f}% "
        f"({proc['ram_used_mb']}/{proc['ram_total_mb']} МБ)",
        f"Процесс: {proc['proc_rss_mb']} МБ RSS",
        f"Диск: {proc['disk_percent']:.1f}% ({proc['disk_used_gb']}/{proc['disk_total_gb']} ГБ)",
        f"GPU: {gpu_line}",
        "",
        "<b>Производительность (24 ч)</b>",
        f"Запросов: {req['total_24h']} (в час: {req['per_hour']})",
        f"Успешных: {_nd(req['success_rate'])}%",
        f"Ошибок: {req['errors_24h']}",
        f"Среднее время ответа: {_nd(req['avg_latency_ms'])} мс",
        f"Медиана: {_nd(lat['median_ms'])} мс · P95: {_nd(lat['p95_ms'])} мс",
        f"Очередь (к генерациям пока не подключена): {queue['queue_size']} · активных: {queue['active']}"
        f"/{queue['max_concurrent']}",
        f"Обращений в работе: {data['pending_tickets']}",
    ]
    return "\n".join(lines)


# --- авто-обновление ---
_auto_task: Optional[asyncio.Task] = None
_auto_chat: Optional[int] = None
_auto_msg: Optional[int] = None
_auto_enabled = False


async def _auto_loop() -> None:
    global _auto_task
    from app.database.session import create_session

    while _auto_enabled:
        try:
            await asyncio.sleep(10)
            if not _auto_enabled or _auto_chat is None or _auto_msg is None:
                break
            session = create_session()
            try:
                text = await monitoring_text(session)
            finally:
                await session.close()
            from app.core.bot import get_bot

            bot = get_bot()
            await bot.edit_message_text(
                text,
                chat_id=_auto_chat,
                message_id=_auto_msg,
                reply_markup=monitoring_kb(auto=True),
                parse_mode="HTML",
            )
        except asyncio.CancelledError:
            break
        except Exception:  # noqa: BLE001
            # Сообщение не изменилось или бот недоступен — просто продолжаем
            pass


@router.callback_query(F.data == "a:mon")
async def cb_monitoring(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    global _auto_chat, _auto_msg
    if await ensure_admin(callback, user, settings, Permission.MONITORING) is None:
        return
    text = await monitoring_text(session)
    _auto_chat = callback.message.chat.id
    _auto_msg = callback.message.message_id
    await admin_edit(callback, text, monitoring_kb(auto=_auto_enabled))


@router.callback_query(F.data == "a:mon_auto_on")
async def cb_mon_auto_on(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    global _auto_task, _auto_enabled, _auto_chat, _auto_msg
    if await ensure_admin(callback, user, settings, Permission.MONITORING) is None:
        return
    _auto_enabled = True
    _auto_chat = callback.message.chat.id
    _auto_msg = callback.message.message_id
    if _auto_task is None or _auto_task.done():
        _auto_task = asyncio.create_task(_auto_loop(), name="mon-auto")
    text = await monitoring_text(session)
    await admin_edit(callback, text, monitoring_kb(auto=True))
    await callback.answer("Авто-обновление включено (каждые 10 с)")


@router.callback_query(F.data == "a:mon_auto_off")
async def cb_mon_auto_off(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    global _auto_enabled
    if await ensure_admin(callback, user, settings, Permission.MONITORING) is None:
        return
    _auto_enabled = False
    text = await monitoring_text(session)
    await admin_edit(callback, text, monitoring_kb(auto=False))
    await callback.answer("Авто-обновление выключено")
