"""Панель управления: главный экран, предпросмотр тарифов."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.config import Settings
from app.core.permissions import Permission
from app.database.models import User
from app.keyboards.admin import dashboard_kb, preview_kb, group_kb
from app.admin.common import admin_edit, ensure_admin, log_action

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="admin_dashboard")
_system_check_lock = asyncio.Lock()


async def dashboard_text(
    session: "AsyncSession", settings: Settings
) -> str:
    from sqlalchemy import func, select

    from app.database.models import (
        Payment,
        PaymentStatus,
        SupportTicket,
        Subscription,
        SubStatus,
        TicketStatus,
    )

    total_users = int(
        (await session.execute(select(func.count(User.telegram_id)))).scalar() or 0
    )
    day_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    active_now = int(
        (
            await session.execute(
                select(func.count(User.telegram_id)).where(
                    User.last_active_at >= datetime.utcnow() - timedelta(minutes=5)
                )
            )
        ).scalar()
        or 0
    )
    active_subs = int(
        (
            await session.execute(
                select(func.count(Subscription.id)).where(
                    Subscription.status == SubStatus.ACTIVE.value,
                    Subscription.expires_at > datetime.utcnow(),
                )
            )
        ).scalar()
        or 0
    )
    new_tickets = int(
        (
            await session.execute(
                select(func.count(SupportTicket.id)).where(
                    SupportTicket.status == TicketStatus.NEW.value
                )
            )
        ).scalar()
        or 0
    )
    stars_today = int(
        (
            await session.execute(
                select(func.coalesce(func.sum(Payment.amount_stars), 0)).where(
                    Payment.created_at >= day_start,
                    Payment.status.in_(
                        [
                            PaymentStatus.COMPLETED.value,
                            PaymentStatus.PENDING_ACTIVATION.value,
                        ]
                    ),
                )
            )
        ).scalar()
        or 0
    )
    ok = True
    return (
        "╭────────────────────────────╮\n"
        "│    👑 NEXUS AI ADMIN       │\n"
        "╰────────────────────────────╯\n\n"
        f"🟢 Состояние: {'работает' if ok else 'ошибка'}\n"
        f"👥 Пользователей: {total_users}\n"
        f"🟢 Активных сейчас (5 мин): {active_now}\n"
        f"💎 Активных подписок: {active_subs}\n"
        f"🎫 Новых обращений: {new_tickets}\n"
        f"⭐ Получено сегодня: {stars_today} ⭐\n"
    )


@router.callback_query(F.data == "a:dash")
async def cb_dashboard(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.VIEW_ADMIN) is None:
        return
    text = await dashboard_text(session, settings)
    await admin_edit(callback, text, dashboard_kb())


@router.callback_query(F.data == "a:system_check")
async def cb_system_check(callback: CallbackQuery, session: "AsyncSession", user: User, settings: Settings) -> None:
    # Действие обновляет реестр и требует тех же прав, что и управление ключами.
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    if _system_check_lock.locked():
        await callback.answer("Проверка уже выполняется. Дождитесь результата.", show_alert=True)
        return
    async with _system_check_lock:
        await callback.answer("Проверка запущена")
        progress = await callback.message.answer("⏳ Проверяю систему и обновляю каталог Polza. Платные AI-запросы не отправляются.")
        from app.services.system_check import run_check
        try:
            report = await run_check(session, settings, callback.bot, user.telegram_id)
        except Exception:
            await session.rollback()
            # Не пишем детали ошибки: в сетевом ответе потенциально могут быть секреты.
            logger.error("Не удалось завершить системную проверку")
            report = "❌ Проверка не завершена. Неподтверждённые изменения отменены; проверьте журнал и подключение к базе."
        try:
            await log_action(session, user, settings, "system_check", "system", "", "проверка и обновление реестра")
            await session.commit()
        except Exception:
            await session.rollback()
            report += "\n⚠️ Не удалось записать действие в аудит."
        try:
            await progress.edit_text(report, parse_mode="HTML")
        except Exception:
            await callback.message.answer(report, parse_mode="HTML")


# ------------------------------------------------- групповые подменю панели


@router.callback_query(F.data == "a:money")
async def cb_group_money(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    """💰 Финансы и акции."""
    if await ensure_admin(callback, user, settings, Permission.VIEW_ADMIN) is None:
        return
    await admin_edit(
        callback,
        "💰 <b>Финансы и акции</b>",
        group_kb(
            [
                ("💰 Финансы и платежи", "a:fin"),
                ("🪙 AI-кредиты", "a:credits"),
                ("🎁 Акции и промокоды", "a:promo"),
            ]
        ),
    )


@router.callback_query(F.data == "a:stats")
async def cb_group_stats(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    """📊 Статистика."""
    if await ensure_admin(callback, user, settings, Permission.VIEW_ADMIN) is None:
        return
    await admin_edit(
        callback,
        "📊 <b>Статистика</b>",
        group_kb(
            [
                ("📊 Мониторинг системы", "a:mon"),
                ("💎 Управление подписками", "a:subs"),
                ("📜 Журнал действий", "a:logs:0"),
                ("📋 История запросов", "a:reqhistory:0"),
            ]
        ),
    )


@router.callback_query(F.data == "a:tech")
async def cb_group_tech(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    """🔑 API и модели."""
    if await ensure_admin(callback, user, settings, Permission.VIEW_ADMIN) is None:
        return
    await admin_edit(
        callback,
        "🔑 <b>API и модели</b>",
        group_kb(
            [
                ("🤖 Управление нейросетями", "a:models:0"),
                ("🔑 Реестр API", "a:api"),
                ("🎛 Лимиты тарифов", "a:limits"),
                ("⚡ Лимиты запросов API и пользователей", "a:reqquota"),
            ]
        ),
    )


@router.callback_query(F.data == "a:comm")
async def cb_group_comm(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    """📢 Рассылки и поддержка."""
    if await ensure_admin(callback, user, settings, Permission.VIEW_ADMIN) is None:
        return
    await admin_edit(
        callback,
        "📢 <b>Рассылки и поддержка</b>",
        group_kb(
            [
                ("📢 Рассылка", "a:bcast"),
                ("🛟 Поддержка", "a:tickets:0"),
            ]
        ),
    )


# ------------------------------------------------------------- предпросмотр


@router.callback_query(F.data == "a:preview")
async def cb_preview_menu(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.VIEW_ADMIN) is None:
        return
    current = user.preview_plan
    text = (
        "👁 <b>Предпросмотр тарифа</b>\n\n"
        "Позволяет увидеть интерфейс и лимиты выбранного тарифа.\n"
        "Не меняет настоящую роль, платежи и баланс владельца.\n\n"
        f"Текущий предпросмотр: <b>{(current or 'выключен').upper()}</b>"
    )
    await admin_edit(callback, text, preview_kb(current))


@router.callback_query(F.data.startswith("a:preview:"))
async def cb_preview_set(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.VIEW_ADMIN) is None:
        return
    value = callback.data.split(":")[2]
    if value == "reset":
        user.preview_plan = None
        await session.flush()
        await callback.answer("Предпросмотр выключен", show_alert=False)
    else:
        if value not in {"free", "trial", "premium", "pro", "owner"}:
            await callback.answer("Недопустимый тариф", show_alert=True)
            return
        user.preview_plan = value
        await session.flush()
        await log_action(
            session, user, settings, "preview_set", "user",
            str(user.telegram_id), f"plan={value}",
        )
        await callback.answer(f"Предпросмотр: {value.upper()}", show_alert=False)
    # Обновляем меню предпросмотра
    await cb_preview_menu(callback, session, user, settings)


@router.callback_query(F.data == "a:exit")
async def cb_exit_admin(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    """Переключение в пользовательский режим (без изменения роли)."""
    from app.handlers.start import show_menu

    await callback.answer("Пользовательский режим")
    await show_menu(callback, session, user, settings)
