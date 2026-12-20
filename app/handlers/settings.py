"""Настройки пользователя: уведомления, рассылка, удаление данных."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Message

from app.database.models import User
from app.keyboards.user import settings_kb

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

router = Router(name="user_settings")


async def _edit(callback: CallbackQuery, text: str, markup=None) -> None:
    try:
        await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
        await callback.answer()
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc):
            await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
        await callback.answer()


async def show_settings(
    callback: CallbackQuery, session: "AsyncSession", user: User
) -> None:
    text = (
        "⚙️ <b>Настройки</b>\n\n"
        f"📢 Рассылка: {'выкл' if user.mute_broadcast else 'вкл'}\n"
        f"🔔 Уведомления о лимитах: {'вкл' if user.notify_limits else 'выкл'}\n\n"
        "Управляйте уведомлениями и рассылкой или удалите историю диалогов."
    )
    await _edit(callback, text, settings_kb(user.mute_broadcast, user.notify_limits))


@router.callback_query(F.data == "u:mute")
async def cb_mute(
    callback: CallbackQuery, session: "AsyncSession", user: User
) -> None:
    user.mute_broadcast = not user.mute_broadcast
    await session.flush()
    await show_settings(callback, session, user)


@router.callback_query(F.data == "u:notify")
async def cb_notify(
    callback: CallbackQuery, session: "AsyncSession", user: User
) -> None:
    user.notify_limits = not user.notify_limits
    await session.flush()
    await show_settings(callback, session, user)


@router.callback_query(F.data == "u:deldata")
async def cb_deldata(callback: CallbackQuery) -> None:
    from app.keyboards.user import delete_data_kb

    await _edit(
        callback,
        "🗑 <b>Удаление данных</b>\n\n"
        "Будет удалена вся история диалогов с ИИ.\n"
        "Действие необратимо. Продолжить?",
        delete_data_kb(1),
    )
