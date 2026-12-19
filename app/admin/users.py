"""Управление пользователями: список, поиск, карточка, действия."""

from __future__ import annotations

import csv
import io
import logging
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Optional

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, BufferedInputFile, Message

from app.config import Settings
from app.core.permissions import Permission
from app.database.models import Plan, SubSource, TxKind, User
from app.keyboards.admin import (
    back_to_dashboard,
    block_duration_kb,
    credits_action_kb,
    grant_plan_kb,
    user_card_kb,
    user_list_kb,
)
from app.admin.common import admin_edit, ensure_admin, log_action, page_total
from app.services import credits as credits_service
from app.services import subscriptions as subs_service
from app.states import AdminStates

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="admin_users")

PAGE_SIZE = 8


async def _users_page(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    page: int,
    query: Optional[str] = None,
    plan: Optional[str] = None,
    blocked: Optional[bool] = None,
) -> None:
    from app.database.repositories import users as users_repo
    from app.utils.text import truncate

    if await ensure_admin(callback, user, settings, Permission.MANAGE_USERS) is None:
        return
    # Ищем с большим запасом для фильтрации
    found = await users_repo.search_users(
        session, query=query, plan=plan, blocked=blocked, offset=0, limit=200
    )
    total = len(found)
    total_pages = page_total(total, PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = found[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    rows = []
    for u in chunk:
        label = u.first_name or u.username or str(u.telegram_id)
        if u.username:
            label = f"@{u.username}"
        rows.append((u.telegram_id, truncate(label, 24), u.plan))
    title = "👥 <b>Пользователи</b>"
    if query:
        title += f"\nПоиск: <code>{query}</code>"
    if plan:
        title += f"\nФильтр: {plan.upper()}"
    if blocked:
        title += "\nФильтр: заблокированные"
    title += f"\nВсего: {total} · Страница {page + 1}/{total_pages}"
    await admin_edit(callback, title, user_list_kb(rows, page, total_pages))


@router.callback_query(F.data.startswith("a:users:"))
async def cb_users(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    parts = callback.data.split(":")
    # Не-числовая часть — спец. команды (export и т.п.)
    if len(parts) > 2 and not parts[2].isdigit():
        if parts[2] == "export":
            await cb_export(callback, session, user, settings)
        return
    page = int(parts[2]) if len(parts) > 2 else 0
    blocked = parts[3] == "blocked" if len(parts) > 3 else None
    await _users_page(callback, session, user, settings, page, blocked=blocked)


@router.callback_query(F.data == "a:usearch")
async def cb_usearch(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminStates.user_search)
    await callback.answer()
    await callback.message.answer(
        "🔍 Введите Telegram ID, username (без @) или имя для поиска:"
    )


@router.message(AdminStates.user_search, F.text)
async def on_usearch(
    message: Message,
    state: FSMContext,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(
        _FakeCallback(message), user, settings, Permission.MANAGE_USERS
    ) is None:
        await state.clear()
        return
    await state.clear()
    query = (message.text or "").strip()
    from app.database.repositories import users as users_repo

    found = await users_repo.search_users(session, query=query, offset=0, limit=50)
    if not found:
        await message.answer("Никого не найдено.")
        return
    if len(found) == 1:
        await _show_card(message, session, found[0], user, settings)
        return
    rows = []
    for u in found[:PAGE_SIZE]:
        label = f"@{u.username}" if u.username else (u.first_name or str(u.telegram_id))
        rows.append((u.telegram_id, label[:24], u.plan))
    await message.answer(
        f"Найдено: {len(found)}. Выберите:",
        reply_markup=user_list_kb(rows, 0, page_total(len(found), PAGE_SIZE)),
    )


class _FakeCallback:
    """Заглушка CallbackQuery для проверки прав из Message-хендлера."""

    def __init__(self, message: Message):
        self.message = message
        self.from_user = message.from_user

    async def answer(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None


async def _show_card(
    target: Message | CallbackQuery,
    session: "AsyncSession",
    target_user: User,
    actor: User,
    settings: Settings,
) -> None:
    from app.database.repositories import payments as payments_repo
    from app.database.repositories import tickets as tickets_repo
    from app.utils.formatting import format_credits, format_datetime

    blocked = bool(
        target_user.blocked_until and target_user.blocked_until > datetime.utcnow()
    )
    purchases = await payments_repo.list_user_payments(
        session, target_user.telegram_id, limit=5
    )
    subs = await payments_repo.list_user_subscriptions(
        session, target_user.telegram_id, limit=3
    )
    tickets_count = await tickets_repo.count_user_open_tickets(
        session, target_user.telegram_id
    )
    text = (
        f"👤 <b>Карточка пользователя</b>\n\n"
        f"Имя: {target_user.first_name or '—'}"
        f"{' (@' + target_user.username + ')' if target_user.username else ''}\n"
        f"ID: <code>{target_user.telegram_id}</code>\n"
        f"Регистрация: {format_datetime(target_user.created_at)} UTC\n"
        f"Активность: {format_datetime(target_user.last_active_at)} UTC\n"
        f"Роль: {target_user.role}\n"
        f"Тариф: {target_user.plan.upper()} "
        f"(до {format_datetime(target_user.plan_expires_at)})\n"
        f"TRIAL: {'использован' if target_user.trial_used else 'нет'}\n"
        f"Кредиты: {format_credits(target_user.credits)} NC\n"
        f"Запросов: {target_user.requests_total}\n"
        f"Токены: {target_user.tokens_in_total}/{target_user.tokens_out_total}\n"
        f"Обращений открыто: {tickets_count}\n"
        f"Предупреждений: {target_user.warnings}\n"
        f"Блокировка: "
        + (
            f"до {format_datetime(target_user.blocked_until)} UTC"
            if blocked
            else "нет"
        )
        + "\n"
        f"Покупок: {len(purchases)} · Подписок: {len(subs)}\n"
    )
    if purchases:
        text += "\n<b>Последние покупки:</b>\n"
        for p in purchases:
            text += (
                f"• {p.created_at:%d.%m} — {p.plan.upper()} — "
                f"{p.amount_stars} ⭐ ({p.status})\n"
            )
    markup = user_card_kb(target_user.telegram_id, blocked)
    if isinstance(target, CallbackQuery):
        await admin_edit(target, text, markup)
    else:
        await target.answer(text, reply_markup=markup)


@router.callback_query(F.data.startswith("a:u:"))
async def cb_user_card(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_USERS) is None:
        return
    parts = callback.data.split(":")
    # a:u:<id> | a:u:<id>:<action> | a:u:<id>:<action>:<arg>
    try:
        target_id = int(parts[2])
    except (IndexError, ValueError):
        await callback.answer("Некорректный ID", show_alert=True)
        return
    target_user = await session.get(User, target_id)
    if target_user is None:
        await callback.answer("Пользователь не найден", show_alert=True)
        return

    action = parts[3] if len(parts) > 3 else None
    if action is None:
        await _show_card(callback, session, target_user, user, settings)
        return

    arg = parts[4] if len(parts) > 4 else None
    await _handle_action(
        callback, session, user, settings, target_user, action, arg, state=state
    )


async def _handle_action(
    callback: CallbackQuery,
    session: "AsyncSession",
    actor: User,
    settings: Settings,
    target: User,
    action: str,
    arg: Optional[str],
    state: Optional[FSMContext],
) -> None:
    """Действия администратора над пользователем (с подтверждениями)."""
    from app.utils.formatting import format_credits

    if action == "grant" and arg is None:
        await admin_edit(
            callback,
            f"💎 Выдача подписки — {target.first_name or target.telegram_id}",
            grant_plan_kb(target.telegram_id),
        )
        return

    if action == "grant" and arg:
        if arg not in {"trial", "premium", "pro"}:
            await callback.answer("Недопустимый тариф", show_alert=True)
            return
        await subs_service.grant_manual(
            session, target.telegram_id, arg, timedelta(days=30), actor.telegram_id
        )
        await log_action(
            session, actor, settings, "sub_grant", "user",
            str(target.telegram_id), f"plan={arg} (manual)",
        )
        await session.commit()
        await callback.answer(f"{arg.upper()} выдан на 30 дней", show_alert=True)
        await _show_card(callback, session, target, actor, settings)
        return

    if action == "cancel_sub":
        # Отмена активной подписки
        from app.database.repositories import payments as payments_repo
        from app.database.models import SubStatus

        sub = await payments_repo.get_active_subscription(session, target.telegram_id)
        if sub is None:
            await callback.answer("Активной подписки нет", show_alert=True)
            return
        await subs_service.cancel(session, sub.id)
        await log_action(
            session, actor, settings, "sub_cancel", "user",
            str(target.telegram_id), f"sub_id={sub.id}",
        )
        await session.commit()
        await callback.answer("Подписка отменена", show_alert=True)
        await _show_card(callback, session, target, actor, settings)
        return

    if action == "credits" and arg is None:
        await admin_edit(
            callback,
            f"🪙 Начисление кредитов — {target.first_name or target.telegram_id}\n"
            f"Баланс: {format_credits(target.credits)} NC",
            credits_action_kb(target.telegram_id, "credits"),
        )
        return

    if action == "debit" and arg is None:
        await admin_edit(
            callback,
            f"🪙 Списание кредитов — {target.first_name or target.telegram_id}\n"
            f"Баланс: {format_credits(target.credits)} NC",
            credits_action_kb(target.telegram_id, "debit"),
        )
        return

    if action == "credits" and arg:
        amount = Decimal(arg)
        await credits_service.accrue(
            session, target.telegram_id, amount,
            kind=TxKind.MANUAL_GRANT.value, reason="Начисление администратором",
        )
        await log_action(
            session, actor, settings, "credits_grant", "user",
            str(target.telegram_id), f"+{amount} NC",
        )
        await session.commit()
        await callback.answer(f"Начислено {amount:g} NC", show_alert=True)
        await _show_card(callback, session, target, actor, settings)
        return

    if action == "debit" and arg:
        amount = Decimal(arg)
        try:
            await credits_service.charge(
                session, target.telegram_id, amount,
                reason="Списание администратором",
            )
        except credits_service.InsufficientCredits as exc:
            await callback.answer(
                f"Недостаточно: баланс {exc.balance:g} NC", show_alert=True
            )
            return
        await log_action(
            session, actor, settings, "credits_debit", "user",
            str(target.telegram_id), f"-{amount} NC",
        )
        await session.commit()
        await callback.answer(f"Списано {amount:g} NC", show_alert=True)
        await _show_card(callback, session, target, actor, settings)
        return

    if action == "reset_limits":
        from app.database.models import LimitPeriod
        from sqlalchemy import delete

        await session.execute(
            delete(LimitPeriod).where(LimitPeriod.user_id == target.telegram_id)
        )
        await log_action(
            session, actor, settings, "limits_reset", "user",
            str(target.telegram_id), None,
        )
        await session.commit()
        await callback.answer("Лимиты сброшены", show_alert=True)
        return

    if action == "message":
        if state is None:
            await callback.answer("Состояние недоступно", show_alert=True)
            return
        await state.set_state(AdminStates.user_message)
        await state.update_data(msg_to=target.telegram_id)
        await callback.answer()
        await callback.message.answer(
            f"✉️ Сообщение для {target.first_name or target.telegram_id}:"
        )
        return

    if action == "warn":
        target.warnings += 1
        await log_action(
            session, actor, settings, "user_warn", "user",
            str(target.telegram_id), f"total={target.warnings}",
        )
        await session.commit()
        await callback.answer("Предупреждение выдано", show_alert=True)
        await _show_card(callback, session, target, actor, settings)
        return

    if action == "block" and arg is None:
        await admin_edit(
            callback,
            f"🚫 Блокировка — {target.first_name or target.telegram_id}\n"
            "Выберите срок. Причина будет указана в сообщении о блокировке.",
            block_duration_kb(target.telegram_id),
        )
        return

    if action == "block" and arg:
        hours = int(arg)
        now = datetime.utcnow()
        if hours < 0:
            target.blocked_until = now + timedelta(days=365 * 100)
        else:
            target.blocked_until = now + timedelta(hours=hours)
        target.block_reason = "Нарушение правил сервиса"
        await log_action(
            session, actor, settings, "user_block", "user",
            str(target.telegram_id), f"hours={hours}",
        )
        await session.commit()
        # Уведомляем пользователя
        try:
            await callback.bot.send_message(
                target.telegram_id,
                f"⛔ Вы заблокированы до {target.blocked_until:%d.%m.%Y %H:%M} UTC.\n"
                "Причина: нарушение правил сервиса.\n"
                "Обжаловать: /start → 🛟 Поддержка.",
            )
        except Exception:  # noqa: BLE001
            pass
        await callback.answer("Пользователь заблокирован", show_alert=True)
        await _show_card(callback, session, target, actor, settings)
        return

    if action == "unblock":
        target.blocked_until = None
        target.block_reason = None
        await log_action(
            session, actor, settings, "user_unblock", "user",
            str(target.telegram_id), None,
        )
        await session.commit()
        await callback.answer("Разблокирован", show_alert=True)
        await _show_card(callback, session, target, actor, settings)
        return

    await callback.answer("Неизвестное действие", show_alert=True)


# Личное сообщение пользователю обрабатывается единым хендлером
# AdminStates.user_message в app/admin/support.py (одно состояние — один хендлер).


# ------------------------------------------------------------- экспорт CSV


@router.callback_query(F.data == "a:users:export")
async def cb_export(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_USERS) is None:
        return
    from sqlalchemy import select

    rows = (
        (await session.execute(select(User).order_by(User.created_at.desc()))).scalars()
    ).all()
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(
        [
            "telegram_id", "username", "first_name", "role", "plan",
            "plan_expires_at", "trial_used", "credits", "requests_total",
            "tokens_in", "tokens_out", "created_at", "last_active_at",
            "blocked_until", "warnings",
        ]
    )
    for u in rows:
        writer.writerow(
            [
                u.telegram_id, u.username or "", u.first_name or "", u.role,
                u.plan,
                u.plan_expires_at.isoformat() if u.plan_expires_at else "",
                int(u.trial_used), str(u.credits), u.requests_total,
                u.tokens_in_total, u.tokens_out_total,
                u.created_at.isoformat(), u.last_active_at.isoformat(),
                u.blocked_until.isoformat() if u.blocked_until else "",
                u.warnings,
            ]
        )
    data = buffer.getvalue().encode("utf-8-sig")
    await callback.message.answer_document(
        BufferedInputFile(data, filename="nexus_users.csv"),
        caption="📊 Экспорт пользователей (CSV)",
    )
    await log_action(
        session, user, settings, "users_export", "user", None,
        f"rows={len(rows)}",
    )
    await callback.answer()
