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
    else:
        from sqlalchemy import select
        from app.database.models import AIModel

        default_model = (await session.execute(
            select(AIModel).where(AIModel.is_default.is_(True), AIModel.enabled.is_(True))
            .order_by(AIModel.priority, AIModel.id).limit(1)
        )).scalar_one_or_none()
        if default_model is not None:
            model_label = default_model.display_name + " (по умолчанию)"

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

    # Последний ответ только текущего пользователя: реальное время запроса,
    # а не обещанная скорость модели или производительность устройства.
    from sqlalchemy import select
    from app.database.models import RequestStat
    last = (await session.execute(
        select(RequestStat).where(
            RequestStat.user_id == user.telegram_id, RequestStat.status == "ok",
            RequestStat.kind == "chat", RequestStat.latency_ms > 0,
            RequestStat.tokens_out > 0,
        ).order_by(RequestStat.id.desc()).limit(1)
    )).scalar_one_or_none()
    speed = "—" if last is None else f"≈ {last.tokens_out * 1000 / last.latency_ms:.1f} токенов/с"

    return (
        "╭──────────────────────────╮\n"
        "│       ✦ NEXUS AI         │\n"
        "╰──────────────────────────╯\n\n"
        f"👋 Привет, {name}!\n\n"
        f"🤖 Модель: {model_label}\n"
        f"💎 Подписка: {plan.value.upper()}\n"
        f"⚡ Сообщения: {msgs_txt}\n"
        f"🪙 AI-кредиты: {balance:g} NC\n"
        f"⏱ Скорость последнего ответа: {speed} (с учётом ожидания)\n\n"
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
    if message.chat.type == "private":
        from app.services.group_accounts import link_private_account
        await link_private_account(session, user.telegram_id)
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


@router.callback_query(F.data == "m:startup_menu")
async def cb_startup_menu(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    await show_menu(callback, session, user, settings, edit=False)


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


@router.callback_query(F.data.in_({"m:generate", "m:account", "m:photo", "m:docs"}))
async def cb_section(callback: CallbackQuery) -> None:
    """Компактные разделы и инструкции для отправки файлов."""
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    data = callback.data
    b = InlineKeyboardBuilder()
    if data == "m:generate":
        text = "🎨 <b>Генерации</b>\n\nИнтеграции пока в разработке."
        for title, target in (("🎨 Изображения", "m:gen_photo"), ("🎬 Видео", "m:video"),
                              ("🎵 Музыка", "m:music"), ("🔊 Звуки", "m:sounds"),
                              ("🧊 3D", "m:s3d"), ("🎙 Голос", "m:voice")):
            b.button(text=title, callback_data=target)
    elif data == "m:account":
        text = "👤 <b>Профиль и подписка</b>"
        for title, target in (("👤 Профиль", "m:profile"), ("🪙 Купить NC", "s:buy_credits"), ("💎 Подписки и промокод", "m:subs"),
                              ("⚡ Лимиты", "m:limits")):
            b.button(text=title, callback_data=target)
    elif data == "m:photo":
        text = "📷 <b>Анализ фото</b>\n\nОтправьте фотографию в этот чат. Для анализа нужна доступная модель с поддержкой изображений."
    else:
        text = "📄 <b>Документы</b>\n\nОтправьте файл в этот чат: PDF, DOCX, TXT, CSV, XLSX, JSON или исходный код."
    b.button(text="🏠 Главное меню", callback_data="m:menu")
    b.adjust(1)
    await callback.message.edit_text(text, reply_markup=b.as_markup())
    await callback.answer()


@router.callback_query(F.data == "m:models")
async def cb_legacy_models(callback: CallbackQuery, session: "AsyncSession", user: User, settings: Settings) -> None:
    from app.handlers.chat import _show_models
    await _show_models(callback, session, user, settings, page=0)


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state) -> None:
    await state.clear()
    await message.answer("Действие отменено. Откройте меню командой /start.")
