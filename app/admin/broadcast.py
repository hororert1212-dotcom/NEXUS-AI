"""📢 Рассылки: аудитория, предпросмотр, отправка, статистика."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.config import Settings
from app.core.permissions import Permission
from app.database.models import Broadcast, User
from app.keyboards.admin import (
    back_to_dashboard,
    broadcast_audience_kb,
    broadcast_confirm_kb,
)
from app.admin.common import admin_edit, ensure_admin, log_action
from app.states import AdminStates
from app.utils.text import split_message, truncate

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="admin_broadcast")

# Telegram-лимит: ~30 сообщений/сек на бота; используем запас
SEND_DELAY_S = 0.05

AUDIENCE_LABELS = {
    "all": "Все пользователи",
    "free": "Только FREE",
    "trial": "Только TRIAL",
    "premium": "Только PREMIUM",
    "pro": "Только PRO",
    "active": "Активные за 7 дней",
    "expired": "С истёкшей подпиской",
}


async def _audience_query(session, audience: str):  # noqa: ANN001
    from sqlalchemy import select

    stmt = select(User)
    now = datetime.utcnow()
    if audience == "free":
        stmt = stmt.where(User.plan == "free")
    elif audience in {"trial", "premium", "pro"}:
        stmt = stmt.where(User.plan == audience)
    elif audience == "active":
        stmt = stmt.where(User.last_active_at >= now - timedelta(days=7))
    elif audience == "expired":
        stmt = stmt.where(
            User.plan != "free",
            User.plan_expires_at.is_not(None),
            User.plan_expires_at <= now,
        )
    return stmt


@router.callback_query(F.data.startswith("a:bcast"))
async def cb_broadcast(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.BROADCAST) is None:
        return
    parts = callback.data.split(":")

    # a:bcast — выбор аудитории
    if len(parts) == 2:
        await state.clear()
        await admin_edit(
            callback,
            "📢 <b>Рассылка — шаг 1/3</b>\n\nВыберите аудиторию:",
            broadcast_audience_kb(),
        )
        return

    action = parts[1]
    if action == "bcast" and parts[2] in AUDIENCE_LABELS:
        audience = parts[2]
        await state.set_state(AdminStates.broadcast_content)
        await state.update_data(b_audience=audience)
        await callback.answer(AUDIENCE_LABELS[audience])
        await callback.message.answer(
            f"📢 Шаг 2/3 — текст рассылки для: <b>{AUDIENCE_LABELS[audience]}</b>.\n"
            "Отправьте текстом (до 4000 символов)."
        )
        return

    if action == "bcast_send":
        await _send(callback, session, user, settings, state)
        return

    if action == "bcast_cancel":
        await state.clear()
        await callback.answer("Рассылка отменена")
        await admin_edit(callback, "📢 Рассылка отменена.", broadcast_audience_kb())
        return


@router.message(AdminStates.broadcast_content, F.text)
async def on_broadcast_text(
    message: Message,
    state: FSMContext,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(_Cb(message), user, settings, Permission.BROADCAST) is None:
        await state.clear()
        return
    text = (message.text or "").strip()
    if not text or len(text) > 4000:
        await message.answer("Текст пустой или длиннее 4000 символов.")
        return
    data = await state.get_data()
    audience = data.get("b_audience", "all")
    await state.update_data(b_text=text, b_stage="confirm")

    # Подсчёт получателей
    stmt = await _audience_query(session, audience)
    from sqlalchemy import func, select

    count = int(
        (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar()
        or 0
    )
    await message.answer(
        "📢 <b>Шаг 3/3 — предпросмотр</b>\n\n"
        f"Аудитория: {AUDIENCE_LABELS[audience]}\n"
        f"Получателей: {count}\n"
        f"Рассылки отключают у пользователей с «выкл» — они будут пропущены.\n\n"
        "———\n"
        f"{truncate(text, 1500)}\n"
        "———\n\nОтправить?",
        reply_markup=broadcast_confirm_kb(),
    )


@router.message(AdminStates.broadcast_content, F.photo | F.document)
async def on_broadcast_media(message: Message, state: FSMContext) -> None:
    await message.answer(
        "Медиа-рассылка появится позже. Отправьте текстом."
    )


async def _send(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    text = data.get("b_text")
    audience = data.get("b_audience", "all")
    if not text:
        await callback.answer("Нет текста", show_alert=True)
        return
    await state.clear()

    if await ensure_admin(callback, user, settings, Permission.BROADCAST) is None:
        return

    stmt = await _audience_query(session, audience)
    recipients = list((await session.execute(stmt)).scalars())

    record = Broadcast(
        admin_id=user.telegram_id,
        audience=audience,
        text=text,
        status="sending",
        total_count=len(recipients),
        created_at=datetime.utcnow(),
    )
    session.add(record)
    await log_action(
        session, user, settings, "broadcast_start", "broadcast",
        str(len(recipients)), f"audience={audience}",
    )
    await session.commit()
    await callback.answer(f"Отправляю {len(recipients)} получателям…")

    sent = failed = 0
    bot = callback.bot
    for recipient in recipients:
        if recipient.mute_broadcast:
            continue
        try:
            for part in split_message(text, limit=4000):
                await bot.send_message(recipient.telegram_id, part)
            sent += 1
        except Exception:  # noqa: BLE001 - бот заблокирован и т.п.
            failed += 1
        await asyncio.sleep(SEND_DELAY_S)

    record.status = "done"
    record.sent_count = sent
    record.failed_count = failed
    record.finished_at = datetime.utcnow()
    await session.commit()

    await callback.message.answer(
        f"✅ Рассылка завершена.\n"
        f"Получателей: {record.total_count}\n"
        f"Доставлено: {sent}\n"
        f"Ошибок: {failed}\n"
        f"Пропущено (рассылка выкл): {record.total_count - sent - failed}"
    )


class _Cb:
    def __init__(self, message: Message):
        self.message = message
        self.from_user = message.from_user

    async def answer(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None
