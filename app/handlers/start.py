"""Старт, главное меню и навигация."""

from __future__ import annotations

import logging
from html import escape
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
    from app.services.display_currency import format_balance
    balance_display = await format_balance(session, user.telegram_id, balance)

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

    from app.services.interface_language import language
    lang = await language(session, user.telegram_id)
    if lang in {'en', 'kk'}:
        words = {
            'en': ('Hello', 'Model', 'Plan', 'Balance', 'Messages', 'Last reply', 'tokens/s', 'including wait time', 'Choose a section or open the chat.'),
            'kk': ('Сәлем', 'Модель', 'Жазылым', 'Баланс', 'Хабарламалар', 'Соңғы жауап', 'токен/с', 'күту уақытын қоса', 'Бөлімді таңдаңыз немесе чатты ашыңыз.'),
        }[lang]
        greeting, model, tariff, balance_title, messages, last_reply, unit, waiting, action = words
        local_speed = '—' if last is None else f'≈ {last.tokens_out * 1000 / last.latency_ms:.1f} {unit}'
        return (f"✦ <b>NEXUS AI</b>\n{greeting}, {escape(name)}!\n\n"
                f"🤖 <b>{model}</b> · {escape(model_label)}\n"
                f"💎 <b>{tariff}</b> · {plan.value.upper()}\n"
                f"🪙 <b>{balance_title}</b> · {balance_display}\n"
                f"⚡ <b>{messages}</b> · {msgs_txt}\n"
                f"⏱ {last_reply} · {local_speed} ({waiting})\n\n{action}")
    return (
        f"✦ <b>NEXUS AI</b>\nПривет, {escape(name)}!\n\n"
        f"🤖 <b>Модель</b> · {escape(model_label)}\n"
        f"💎 <b>Тариф</b> · {plan.value.upper()}\n"
        f"🪙 <b>Баланс</b> · {balance_display}\n"
        f"⚡ <b>Сообщения</b> · {msgs_txt}\n"
        f"⏱ Последний ответ · {speed} (с учётом ожидания)\n\n"
        "Выберите раздел или откройте чат."
    )


async def show_menu(
    event: Message | CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    *,
    edit: bool = True,
    welcome_bonus: bool = False,
) -> None:
    """Отправляет/редактирует главное меню."""
    text = await menu_text(session, user, settings)
    if welcome_bonus:
        from app.services.interface_language import language
        lang = await language(session, user.telegram_id)
        bonus_text = {
            'ru': '🎁 Приветственный бонус: 3000 NC (эквивалент 1 ⭐). Это внутренние кредиты, не перевод Telegram Stars.',
            'en': '🎁 Welcome bonus: 3000 NC (equivalent to 1 ⭐). These are internal credits, not a Telegram Stars transfer.',
            'kk': '🎁 Қош келдіңіз бонусы: 3000 NC (1 ⭐ баламасы). Бұл Telegram Stars аударымы емес, ішкі кредиттер.',
        }
        text += "\n\n" + bonus_text[lang]
    trial_ok = await _trial_available(session, user, settings)
    from app.services.interface_language import language
    markup = main_menu(user, settings, trial_available=trial_ok, lang=await language(session, user.telegram_id))
    if isinstance(event, CallbackQuery) and edit:
        try:
            await event.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
            await event.answer()
            return
        except TelegramBadRequest as exc:
            if "not modified" in str(exc):
                await event.answer()
                return
            # иначе отправляем новым сообщением
    if isinstance(event, CallbackQuery):
        await event.message.answer(text, reply_markup=markup, parse_mode="HTML")
        await event.answer()
    else:
        await event.answer(text, reply_markup=markup, parse_mode="HTML")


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
    user_created: bool = False,
    state=None,
) -> None:
    await _clear_image_input(state)
    if message.chat.type == "private":
        from app.services.group_accounts import link_private_account
        await link_private_account(session, user.telegram_id)
    await show_menu(message, session, user, settings, edit=False, welcome_bonus=user_created)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(HELP_TEXT, parse_mode="HTML")


async def _clear_image_input(state):
    if state is not None:
        from app.handlers.image_generation import ImageInputStates
        if await state.get_state() == ImageInputStates.prompt.state:
            await state.clear()


@router.callback_query(F.data == "m:menu")
async def cb_menu(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state=None,
) -> None:
    await _clear_image_input(state)
    await show_menu(callback, session, user, settings)


@router.callback_query(F.data == "m:startup_menu")
async def cb_startup_menu(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    await show_menu(callback, session, user, settings)


@router.callback_query(F.data == "m:support")
async def cb_support(callback: CallbackQuery, session: "AsyncSession", user: User) -> None:
    from app.handlers.support import show_support_menu
    from app.services.interface_language import language

    await show_support_menu(callback, await language(session, user.telegram_id))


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
async def cb_section(callback: CallbackQuery, session: "AsyncSession", user: User, state=None) -> None:
    """Компактные разделы и инструкции для отправки файлов."""
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from app.services.interface_language import language

    await _clear_image_input(state)
    lang = await language(session, user.telegram_id)
    sections = {
        'ru': {
            'm:generate': ('🎨 <b>Генерации</b>\n\nИзображения — бета для владельца в личном чате. Видео, музыка, звуки и 3D пока не подключены; голос — диагностика.', ['🎨 Изображения', '🎬 Видео', '🎵 Музыка', '🔊 Звуки', '🧊 3D', '🎙 Голос']),
            'm:account': ('👤 <b>Профиль и подписка</b>', ['👤 Профиль', '🪙 Купить NC', '💎 Подписки и промокод', '⚡ Лимиты']),
            'm:photo': ('📷 <b>Анализ фото</b>\n\nОтправьте фотографию с вопросом или без него. Нужна доступная модель с поддержкой изображений. Анализ фото через Polza пока не подключён.', []),
            'm:docs': ('📄 <b>Документы</b>\n\nОтправьте файл в этот чат: PDF, DOCX, TXT, CSV, XLSX, JSON или исходный код.', []),
            'back': '🏠 Главное меню',
        },
        'en': {
            'm:generate': ('🎨 <b>Generation</b>\n\nImages are an owner-only private beta. Video, music, sounds and 3D are not connected; voice offers diagnostics.', ['🎨 Images', '🎬 Video', '🎵 Music', '🔊 Sounds', '🧊 3D', '🎙 Voice']),
            'm:account': ('👤 <b>Profile and subscription</b>', ['👤 Profile', '🪙 Buy NC', '💎 Subscriptions and promo code', '⚡ Limits']),
            'm:photo': ('📷 <b>Photo analysis</b>\n\nSend a photo with or without a question. An available image-capable model is required. Photo analysis through Polza is not yet connected.', []),
            'm:docs': ('📄 <b>Documents</b>\n\nSend a file here: PDF, DOCX, TXT, CSV, XLSX, JSON, or source code.', []),
            'back': '🏠 Main menu',
        },
        'kk': {
            'm:generate': ('🎨 <b>Жасау</b>\n\nСуреттер — иесіне жеке чатта бета. Бейне, музыка, дыбыс және 3D әлі қосылмаған; дауыс диагностикасы бар.', ['🎨 Суреттер', '🎬 Бейне', '🎵 Музыка', '🔊 Дыбыстар', '🧊 3D', '🎙 Дауыс']),
            'm:account': ('👤 <b>Профиль және жазылым</b>', ['👤 Профиль', '🪙 NC сатып алу', '💎 Жазылымдар және промокод', '⚡ Лимиттер']),
            'm:photo': ('📷 <b>Фото талдау</b>\n\nФотосуретті сұрақпен немесе сұрақсыз жіберіңіз. Суреттерді қолдайтын қолжетімді модель қажет. Polza арқылы фото талдау әлі қосылмаған.', []),
            'm:docs': ('📄 <b>Құжаттар</b>\n\nОсы чатқа PDF, DOCX, TXT, CSV, XLSX, JSON файлын немесе бастапқы кодты жіберіңіз.', []),
            'back': '🏠 Басты мәзір',
        },
    }
    text, labels = sections[lang][callback.data]
    targets = {'m:generate': ['m:gen_photo', 'm:video', 'm:music', 'm:sounds', 'm:s3d', 'm:voice'],
               'm:account': ['m:profile', 's:buy_credits', 'm:subs', 'm:limits']}.get(callback.data, [])
    b = InlineKeyboardBuilder()
    for title, target in zip(labels, targets):
        b.button(text=title, callback_data=target)
    b.button(text=sections[lang]['back'], callback_data='m:menu')
    b.adjust(1)
    try:
        await callback.message.edit_text(text, reply_markup=b.as_markup(), parse_mode="HTML")
    except TelegramBadRequest as exc:
        if 'not modified' not in str(exc).lower():
            await callback.message.answer(text, reply_markup=b.as_markup(), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "m:models")
async def cb_legacy_models(callback: CallbackQuery, session: "AsyncSession", user: User, settings: Settings) -> None:
    from app.handlers.chat import _show_models
    await _show_models(callback, session, user, settings, page=0)


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state) -> None:
    await state.clear()
    await message.answer("Действие отменено. Откройте меню командой /start.")
