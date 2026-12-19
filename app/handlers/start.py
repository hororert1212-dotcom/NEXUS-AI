"""Старт, главное меню и навигация."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message

from app.config import Settings
from app.database.models import User
from app.keyboards.main_menu import main_menu
from app.services import limits as limits_service
from app.services import settings_service

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="start")

HELP_TEXT = (
    "📖 <b>NEXUS AI — инструкция</b>\n\n"
    "• 💬 Общение — диалог с нейросетями, переключение моделей\n"
    "• 📷 Анализ фото — отправьте фото (с подписью или без)\n"
    "• 📄 Документы — PDF, DOCX, TXT, CSV, XLSX, JSON, код\n"
    "• 💎 Подписки — FREE / TRIAL / PREMIUM / PRO\n"
    "• ⚡ Лимиты — ваши квоты и время восстановления\n"
    "• 🛟 Поддержка — обращения и ответы сотрудников\n\n"
    "Команды: /start — меню, /help — справка, /new — новый диалог,\n"
    "/models — выбор модели, /paysupport — проблема с оплатой.\n\n"
    "Лимиты обновляются каждые 5 часов, суточные — в 00:00 UTC."
)


async def menu_text(
    session: "AsyncSession", user: User, settings: Settings
) -> str:
    """Текст главного меню с актуальными данными."""
    from app.ai import registry, router as ai_router
    from app.services import credits as credits_service

    plan = limits_service.effective_plan(user, settings)
    name = user.first_name or user.username or "друг"

    # Модель активного диалога
    model_label = "AUTO"
    if user.active_dialog_id:
        from app.database.models import Dialog

        dialog = await session.get(Dialog, user.active_dialog_id)
        if dialog is not None and dialog.model_slug:
            model_label = dialog.model_slug

    # Остаток сообщений
    states = await limits_service.state(session, user.telegram_id, plan.value)
    msg_state = next((s for s in states if s.category == "messages"), None)
    if msg_state is not None:
        if msg_state.limit == -1:
            msgs_txt = "∞"
        elif msg_state.limit == 0:
            msgs_txt = "отключено"
        else:
            msgs_txt = f"{msg_state.remaining}/{msg_state.limit}"
    else:
        msgs_txt = "—"

    balance = await credits_service.balance(session, user.telegram_id)

    return (
        "╭──────────────────────────╮\n"
        "│       ✦ NEXUS AI         │\n"
        "╰──────────────────────────╯\n\n"
        f"👋 Привет, {name}!\n\n"
        f"🤖 Модель: {model_label}\n"
        f"💎 Подписка: {plan.value.upper()}\n"
        f"⚡ Сообщения: {msgs_txt}\n"
        f"🪙 AI-кредиты: {balance:g} NC\n\n"
        "Чем займёмся сегодня?"
    )


async def show_menu(
    event: Message | CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    *,
    edit: bool = True,
) -> None:
    """Отправляет/редактирует главное меню."""
    text = await menu_text(session, user, settings)
    trial_ok = await _trial_available(session, user, settings)
    markup = main_menu(user, settings, trial_available=trial_ok)
    if isinstance(event, CallbackQuery) and edit:
        try:
            await event.message.edit_text(text, reply_markup=markup)
            await event.answer()
            return
        except TelegramBadRequest as exc:
            if "not modified" in str(exc):
                await event.answer()
                return
            # иначе отправляем новым сообщением
    if isinstance(event, CallbackQuery):
        await event.message.answer(text, reply_markup=markup)
        await event.answer()
    else:
        await event.answer(text, reply_markup=markup)


async def _trial_available(
    session: "AsyncSession", user: User, settings: Settings
) -> bool:
    from app.services import subscriptions as subs_service

    promo = await settings_service.trial_promo_enabled(session)
    return promo and subs_service.trial_eligible(user, settings)


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    await show_menu(message, session, user, settings, edit=False)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(HELP_TEXT)


@router.callback_query(F.data == "m:menu")
async def cb_menu(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    await show_menu(callback, session, user, settings)


@router.callback_query(F.data == "m:support")
async def cb_support(callback: CallbackQuery) -> None:
    from app.handlers.support import show_support_menu

    await show_support_menu(callback)


@router.callback_query(F.data == "m:settings")
async def cb_settings(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
) -> None:
    from app.handlers.settings import show_settings

    await show_settings(callback, session, user)


@router.callback_query(F.data == "m:limits")
async def cb_limits(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    from app.handlers.profile import show_limits

    await show_limits(callback, session, user, settings)
