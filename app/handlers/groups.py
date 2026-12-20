"""Групповой чат: явные настройки, отдельная история и безопасные права."""
from __future__ import annotations

import asyncio
import re
from typing import Optional

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select, update

from app.config import Settings
from app.database.models import AIModel, Dialog, GroupDialog, GroupSettings, User
from app.services import chat_service
from app.utils.request_progress import STREAM_PART_LIMIT, run_with_progress
from app.utils.text import split_message

router = Router(name="groups")
router.message.filter(F.chat.type.in_({"group", "supergroup"}))
router.callback_query.filter(F.message.chat.type.in_({"group", "supergroup"}))
# Последовательные запросы одного участника не перемешивают историю.
_locks = [asyncio.Lock() for _ in range(128)]


def _group_lock(chat_id: int, user_id: int) -> asyncio.Lock:
    return _locks[hash((chat_id, user_id)) % len(_locks)]


async def _is_admin(bot, chat_id: int, user_id: int, owner_id: int) -> bool:
    if user_id == owner_id and owner_id:
        return True
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return member.status in {"administrator", "creator"}
    except Exception:
        return False  # если Telegram не подтвердил права, ничего не меняем


def _settings_keyboard(config: GroupSettings, owner: bool) -> InlineKeyboardMarkup:
    mode = "на все сообщения" if config.response_mode == "all" else "по обращению"
    payer = "владелец" if config.payer_mode == "owner" else "автор запроса"
    rows = [
        [InlineKeyboardButton(text=f"Ответы: {mode}", callback_data="g:mode")],
        [InlineKeyboardButton(text=f"Оплата: {payer}" + ("" if owner else " 🔒"), callback_data="g:payer")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_settings(message: Message, session, settings: Settings, user_id: int) -> None:
    config = await session.get(GroupSettings, message.chat.id)
    if config is None:
        config = GroupSettings(chat_id=message.chat.id, response_mode="mention", payer_mode="sender")
        session.add(config)
        await session.flush()
    await message.answer(
        "⚙️ Настройки этой группы\n\n"
        "По обращению: /ai вопрос, ответ боту или @упоминание. "
        "При режиме всех сообщений бот может отвечать на каждую полученную реплику и расходовать NC.\n\n"
        "Групповая история каждого участника отделена от личных диалогов. "
        "Переключать оплату может только владелец бота.\n\n"
        "Для обычных @упоминаний и всех сообщений может понадобиться отключить Privacy Mode в @BotFather. "
        "Команда /ai и ответы боту работают при включённом Privacy Mode.",
        reply_markup=_settings_keyboard(config, user_id == settings.owner_id),
    )


def _directed_text(text: str, username: str, reply_to_bot: bool, mode: str) -> Optional[str]:
    """None — сообщение не адресовано боту; пустая строка — нет текста запроса."""
    text = text.strip()
    # Команды других ботов игнорируем, независимо от режима всех сообщений.
    if text.startswith("/"):
        pieces = text.split(maxsplit=1)
        first = pieces[0]
        rest = pieces[1] if len(pieces) > 1 else ""
        command = first[1:].split("@", 1)
        if command[0].lower() != "ai":
            return None
        if len(command) == 2 and command[1].lower() != username.lower():
            return None
        return rest.strip()
    pattern = rf"(?<![\w])@{re.escape(username)}\b" if username else None
    mentioned = bool(pattern and re.search(pattern, text, flags=re.IGNORECASE))
    if not (mentioned or reply_to_bot or mode == "all"):
        return None
    if mentioned and pattern:
        text = re.sub(pattern, "", text, flags=re.IGNORECASE)
    return text.strip()


async def _get_group_dialog(session, chat_id: int, user_id: int) -> Dialog:
    record = (await session.execute(
        select(GroupDialog).where(GroupDialog.chat_id == chat_id, GroupDialog.user_id == user_id)
    )).scalar_one_or_none()
    if record:
        dialog = await session.get(Dialog, record.dialog_id)
        if dialog and dialog.user_id == user_id:
            return dialog
        raise ValueError("Групповой диалог недоступен")
    default = (await session.execute(
        select(AIModel.slug).where(AIModel.is_default.is_(True), AIModel.enabled.is_(True))
        .order_by(AIModel.priority, AIModel.id).limit(1)
    )).scalar_one_or_none()
    dialog = Dialog(user_id=user_id, title="Групповой диалог", model_slug=default)
    session.add(dialog)
    await session.flush()
    session.add(GroupDialog(chat_id=chat_id, user_id=user_id, dialog_id=dialog.id))
    await session.flush()
    return dialog


@router.message()
async def group_message(message: Message, session=None, user: Optional[User] = None, settings: Optional[Settings] = None) -> None:
    # Ловим все групповые сообщения до личных хендлеров, не анализируя фото/файлы.
    if not user or not session or not settings or not message.from_user or message.from_user.is_bot or message.sender_chat:
        return
    text = (message.text or "").strip()
    if not text:
        return
    me = await message.bot.me()
    username = me.username or ""
    first = text.split(maxsplit=1)[0]
    if first.startswith("/"):
        name, _, target = first[1:].partition("@")
        if target and target.lower() != username.lower():
            return
        if name.lower() == "group_settings":
            if await _is_admin(message.bot, message.chat.id, user.telegram_id, settings.owner_id):
                await _show_settings(message, session, settings, user.telegram_id)
            else:
                await message.answer("⚠️ Настройки доступны администратору группы или владельцу бота.")
            return
    config = await session.get(GroupSettings, message.chat.id)
    mode = config.response_mode if config else "mention"
    reply = message.reply_to_message
    reply_to_bot = bool(reply and reply.from_user and reply.from_user.id == me.id)
    prompt = _directed_text(text, username, reply_to_bot, mode)
    if prompt is None:
        return
    if not prompt:
        await message.answer("Напишите вопрос после /ai или ответьте на сообщение бота.")
        return
    payer = settings.owner_id if config and config.payer_mode == "owner" else user.telegram_id
    if not payer or await session.get(User, payer) is None:
        await message.answer("⚠️ Плательщик не найден. Владелец должен сначала открыть бота в личном чате.")
        return
    async with _group_lock(message.chat.id, user.telegram_id):
        dialog = await _get_group_dialog(session, message.chat.id, user.telegram_id)
        await session.commit()
        outcome = await run_with_progress(
            message,
            lambda on_reserved, on_delta: chat_service.handle_text(
                session, user, settings, prompt, kind="group_chat", preferred_slug=dialog.model_slug,
                dialog_override=dialog, payer_id=payer, on_reserved=on_reserved, on_delta=on_delta,
            ),
            streaming=True,
        )
        if not outcome.ok:
            await message.answer(outcome.user_error or "Ошибка запроса.")
            return
        parts = split_message(outcome.text, limit=STREAM_PART_LIMIT) if outcome.first_part_delivered else split_message(outcome.text)
        for part in parts[1:] if outcome.first_part_delivered else parts:
            await message.answer(part, parse_mode=None)
        who = "владелец" if payer != user.telegram_id else "автор"
        footer = f"🤖 {outcome.model.display_name if outcome.model else '—'} · −{outcome.credits_spent:g} NC ({who})"
        if outcome.latency_ms:
            footer += f" · {outcome.latency_ms / 1000:.1f} с"
        if outcome.warnings:
            footer += "\nℹ️ " + "; ".join(outcome.warnings)
        await message.answer(footer, parse_mode=None)


@router.callback_query(F.data.in_({"g:mode", "g:payer"}))
async def group_settings_callback(callback: CallbackQuery, session=None, user: Optional[User] = None, settings: Optional[Settings] = None) -> None:
    if not user or not session or not settings or not callback.message:
        await callback.answer("Действие недоступно", show_alert=True)
        return
    chat_id = callback.message.chat.id
    if not await _is_admin(callback.bot, chat_id, user.telegram_id, settings.owner_id):
        await callback.answer("Только администратор группы или владелец бота", show_alert=True)
        return
    if callback.data == "g:payer" and user.telegram_id != settings.owner_id:
        await callback.answer("Оплату меняет только владелец бота", show_alert=True)
        return
    config = await session.get(GroupSettings, chat_id)
    if config is None:
        config = GroupSettings(chat_id=chat_id, response_mode="mention", payer_mode="sender")
        session.add(config)
    await session.flush()
    if callback.data == "g:mode":
        desired = "all" if config.response_mode == "mention" else "mention"
        conditions = [GroupSettings.chat_id == chat_id, GroupSettings.response_mode == config.response_mode]
        if desired == "all" and user.telegram_id != settings.owner_id:
            conditions.append(GroupSettings.payer_mode == "sender")
        result = await session.execute(update(GroupSettings).where(*conditions).values(response_mode=desired))
        if not result.rowcount:
            await session.rollback()
            await callback.answer("Режим всех сообщений при оплате владельцем включает только он. Обновите настройки.", show_alert=True)
            return
    else:
        desired = "owner" if config.payer_mode == "sender" else "sender"
        conditions = [GroupSettings.chat_id == chat_id, GroupSettings.payer_mode == config.payer_mode]
        if desired == "owner":
            # Явное включение массовых ответов выполняется отдельно после смены плательщика.
            conditions.append(GroupSettings.response_mode == "mention")
        result = await session.execute(update(GroupSettings).where(*conditions).values(payer_mode=desired))
        if not result.rowcount:
            await session.rollback()
            await callback.answer("Сначала включите ответы по обращению, затем смените плательщика.", show_alert=True)
            return
    await session.commit()
    await session.refresh(config)
    await callback.answer("Настройка сохранена")
    await callback.message.edit_reply_markup(reply_markup=_settings_keyboard(config, user.telegram_id == settings.owner_id))


@router.callback_query()
async def ignore_other_group_callbacks(callback: CallbackQuery) -> None:
    # Личные меню и админ-действия не должны исполняться из группы.
    await callback.answer("Откройте это меню в личном чате с ботом.", show_alert=True)
