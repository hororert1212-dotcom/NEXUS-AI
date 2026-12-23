"""Техническая поддержка (пользователь): создание и переписка по тикетам."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Optional

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.config import Settings
from app.database.models import User
from app.keyboards.user import (
    category_kb,
    support_menu_kb,
    ticket_list_kb,
    ticket_view_kb,
)
from app.services import notifications, support as support_service
from app.services.support_language import text as support_text, categories as support_categories
from app.services.support import CATEGORY_LABELS, STATUS_LABELS
from app.states import SupportStates
from app.utils.text import split_message, truncate

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="support")

PAGE_SIZE = 5


async def show_support_menu(callback: CallbackQuery, lang: str = 'ru') -> None:
    text = support_text(lang, 'menu')
    try:
        await callback.message.edit_text(text, reply_markup=support_menu_kb(lang), parse_mode="HTML")
        await callback.answer()
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc).lower():
            await callback.message.answer(text, reply_markup=support_menu_kb(lang), parse_mode="HTML")
        await callback.answer()


@router.callback_query(F.data == "t:create")
async def cb_create_start(callback: CallbackQuery, state: FSMContext, session: "AsyncSession", user: User) -> None:
    from app.services.interface_language import language
    lang = await language(session, user.telegram_id)
    await state.set_state(SupportStates.category)
    await state.update_data(support_language=lang)
    await callback.answer()
    try:
        await callback.message.edit_text(support_text(lang, 'create'), reply_markup=category_kb(lang), parse_mode='HTML')
    except TelegramBadRequest as exc:
        if 'not modified' not in str(exc).lower():
            await callback.message.answer(support_text(lang, 'create'), reply_markup=category_kb(lang), parse_mode='HTML')


@router.callback_query(SupportStates.category, F.data.startswith("t:cat:"))
async def cb_category(callback: CallbackQuery, state: FSMContext) -> None:
    category = callback.data.split(":", 2)[2]
    data = await state.get_data()
    lang = data.get('support_language', 'ru')
    if category not in CATEGORY_LABELS:
        await callback.answer("Неизвестная категория", show_alert=True)
        return
    await state.update_data(category=category)
    await state.set_state(SupportStates.description)
    await callback.answer(support_categories(lang)[category])
    await callback.message.answer(support_text(lang, 'describe'))


@router.message(SupportStates.description, F.text)
async def cb_description(message: Message, state: FSMContext) -> None:
    from app.utils.validation import MAX_TICKET_DESC, clean_text

    try:
        text = clean_text(message.text or "", MAX_TICKET_DESC, "описание")
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    await state.update_data(description=text)
    data = await state.get_data()
    lang = data.get('support_language', 'ru')
    await state.set_state(SupportStates.attachments)
    await message.answer(support_text(lang, 'attach'), reply_markup=_attach_kb(lang))


def _attach_kb(lang: str = "ru"):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=support_text(lang, "done"), callback_data="t:attach_done")],
            [InlineKeyboardButton(text=support_text(lang, "cancel"), callback_data="t:cancel")],
        ]
    )


@router.message(SupportStates.attachments, F.photo)
async def attach_photo(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    atts = data.get("attachments", [])
    photo = message.photo[-1]
    atts.append(
        {"kind": "photo", "file_id": photo.file_id, "name": "photo.jpg"}
    )
    await state.update_data(attachments=atts)
    await message.answer(
        support_text(data.get('support_language', 'ru'), 'attached').format(
            kind=support_text(data.get('support_language', 'ru'), 'kinds')['photo'], count=len(atts)),
        reply_markup=_attach_kb(data.get("support_language", "ru")),
    )


@router.message(SupportStates.attachments, F.document)
async def attach_document(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    atts = data.get("attachments", [])
    doc = message.document
    atts.append(
        {
            "kind": "document",
            "file_id": doc.file_id,
            "name": doc.file_name or "file",
        }
    )
    await state.update_data(attachments=atts)
    await message.answer(
        support_text(data.get('support_language', 'ru'), 'attached').format(
            kind=support_text(data.get('support_language', 'ru'), 'kinds')['document'], count=len(atts)),
        reply_markup=_attach_kb(data.get("support_language", "ru")),
    )


@router.message(SupportStates.attachments, F.video)
async def attach_video(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    atts = data.get("attachments", [])
    atts.append(
        {"kind": "video", "file_id": message.video.file_id, "name": "video.mp4"}
    )
    await state.update_data(attachments=atts)
    await message.answer(
        support_text(data.get('support_language', 'ru'), 'attached').format(
            kind=support_text(data.get('support_language', 'ru'), 'kinds')['video'], count=len(atts)),
        reply_markup=_attach_kb(data.get("support_language", "ru")),
    )


@router.message(SupportStates.attachments, F.voice)
async def attach_voice(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    atts = data.get("attachments", [])
    atts.append(
        {"kind": "voice", "file_id": message.voice.file_id, "name": "voice.ogg"}
    )
    await state.update_data(attachments=atts)
    await message.answer(
        support_text(data.get('support_language', 'ru'), 'attached').format(
            kind=support_text(data.get('support_language', 'ru'), 'kinds')['voice'], count=len(atts)),
        reply_markup=_attach_kb(data.get("support_language", "ru")),
    )


@router.callback_query(SupportStates.attachments, F.data == "t:attach_done")
async def cb_attach_done(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    atts = data.get("attachments", [])
    lang = data.get('support_language', 'ru')
    text = support_text(lang, 'confirm').format(
        category=support_categories(lang).get(data.get('category'), '—'),
        description=truncate(data.get('description', ''), 500), count=len(atts))
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=support_text(lang, 'confirm_button'), callback_data="t:confirm"),
        InlineKeyboardButton(text=support_text(lang, 'cancel'), callback_data="t:cancel"),
    ]])
    await state.set_state(SupportStates.confirm)
    await callback.message.edit_text(text, reply_markup=markup)
    await callback.answer()


@router.callback_query(SupportStates.confirm, F.data == "t:confirm")
async def cb_confirm(
    callback: CallbackQuery,
    state: FSMContext,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    data = await state.get_data()
    try:
        ticket = await support_service.create_ticket(
            session,
            user,
            category=data.get("category", "other"),
            description=data.get("description", ""),
            attachments=data.get("attachments"),
            settings=settings,
        )
    except support_service.SpamLimited as exc:
        await state.clear()
        await callback.answer("Лимит обращений", show_alert=True)
        await callback.message.answer(f"⛔ {exc}")
        return
    except ValueError as exc:
        await callback.answer("Ошибка", show_alert=True)
        await callback.message.answer(f"❌ {exc}")
        return

    await state.clear()
    lang = data.get('support_language', 'ru')
    await callback.message.edit_text(support_text(lang, 'created').format(
        number=ticket.number, category=support_categories(lang).get(ticket.category, ticket.category)))
    await callback.answer()

    # Уведомление владельцу/администраторам
    from app.keyboards.admin import ticket_admin_kb

    brief = support_service.format_ticket_brief(ticket, user)
    await notifications.notify_owner(
        callback.bot,
        brief,
        session=session,
        key=f"ticket_new:{ticket.number}",
        window=None,
    )
    # Прямая доставка в чат уведомлений с кнопками управления
    target = settings.notify_target
    if target:
        try:
            await callback.bot.send_message(
                target, brief, reply_markup=ticket_admin_kb(ticket.number, "new", False)
            )
        except Exception:  # noqa: BLE001
            logger.warning("Не удалось доставить уведомление о заявке")


@router.callback_query(F.data == "t:cancel")
async def cb_cancel(
    callback: CallbackQuery, state: FSMContext
) -> None:
    data = await state.get_data()
    await state.clear()
    await show_support_menu(callback, data.get('support_language', 'ru'))


# ------------------------------------------------------------ список/просмотр


@router.callback_query(F.data.startswith("t:list:"))
async def cb_list(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
) -> None:
    page = int(callback.data.split(":")[2] or 0)
    from app.database.repositories import tickets as tickets_repo

    all_tickets = await tickets_repo.list_user_tickets(
        session, user.telegram_id, offset=0, limit=50
    )
    rows = [
        (t.number, truncate(t.description.replace("\n", " "), 28), t.status)
        for t in all_tickets
    ]
    total_pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = rows[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    markup = ticket_list_kb(chunk, page, total_pages)
    text = "📂 <b>Мои обращения</b>" if rows else "📂 <b>Мои обращения</b>\n\nОбращений пока нет."
    try:
        await callback.message.edit_text(text, reply_markup=markup)
        await callback.answer()
    except TelegramBadRequest as exc:
        if 'not modified' not in str(exc).lower():
            await callback.message.answer(text, reply_markup=markup)
        await callback.answer()


async def _load_ticket(session, user, number: int):  # noqa: ANN001
    from app.database.repositories import tickets as tickets_repo

    ticket = await tickets_repo.get_by_number(session, number)
    if ticket is None or ticket.user_id != user.telegram_id:
        return None
    return ticket


@router.callback_query(F.data.startswith("t:view:"))
async def cb_view(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
) -> None:
    number = int(callback.data.split(":")[2])
    ticket = await _load_ticket(session, user, number)
    if ticket is None:
        await callback.answer("Обращение не найдено", show_alert=True)
        return
    text = _ticket_text(ticket)
    from datetime import datetime

    reopen = bool(
        ticket.status == "closed"
        and ticket.reopen_until
        and ticket.reopen_until > datetime.utcnow()
    )
    can_rate = ticket.status == "closed" and ticket.rating is None
    markup = ticket_view_kb(number, ticket.status, reopen, can_rate)
    try:
        await callback.message.edit_text(text, reply_markup=markup)
        await callback.answer()
    except TelegramBadRequest as exc:
        if 'not modified' not in str(exc).lower():
            await callback.message.answer(text, reply_markup=markup)
        await callback.answer()


def _ticket_text(ticket) -> str:
    lines = [
        f"🎫 <b>Обращение №{ticket.number}</b>",
        f"Статус: {STATUS_LABELS.get(ticket.status, ticket.status)}",
        f"Категория: {CATEGORY_LABELS.get(ticket.category, ticket.category)}",
        f"Создано: {ticket.created_at:%d.%m.%Y %H:%M} UTC",
        "",
    ]
    for m in ticket.messages:
        if m.author_type == "note":
            continue  # внутренние заметки не показываем
        who = "Вы" if m.author_type == "user" else "🛟 Поддержка"
        if m.text:
            lines.append(f"<b>{who}:</b> {m.text}")
        if m.attachment_kind:
            lines.append(f"{who}: 📎 {m.attachment_kind} {m.attachment_name or ''}")
        lines.append("")
    if ticket.rating:
        lines.append(f"⭐ Ваша оценка: {ticket.rating}/5")
    return "\n".join(lines)


@router.callback_query(F.data.startswith("t:reply:"))
async def cb_reply_start(
    callback: CallbackQuery, state: FSMContext
) -> None:
    number = int(callback.data.split(":")[2])
    await state.set_state(SupportStates.reply)
    await state.update_data(reply_to=number)
    await callback.answer()
    await callback.message.answer(f"✉️ Ваш ответ в обращение №{number}:")


@router.message(SupportStates.reply, F.text | F.photo | F.document | F.voice)
async def cb_reply_send(
    message: Message,
    state: FSMContext,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    data = await state.get_data()
    number = data.get("reply_to")
    ticket = await _load_ticket(session, user, int(number))
    if ticket is None:
        await state.clear()
        await message.answer("Обращение не найдено.")
        return

    attachment = None
    text = message.text or message.caption
    if message.photo:
        attachment = {
            "kind": "photo",
            "file_id": message.photo[-1].file_id,
            "name": "photo.jpg",
        }
    elif message.document:
        attachment = {
            "kind": "document",
            "file_id": message.document.file_id,
            "name": message.document.file_name or "file",
        }
    elif message.voice:
        attachment = {
            "kind": "voice",
            "file_id": message.voice.file_id,
            "name": "voice.ogg",
        }

    await support_service.reply_from_user(
        session, ticket, user, text=text, attachment=attachment
    )
    await state.clear()
    await message.answer(f"✅ Ответ отправлен в обращение №{ticket.number}.")

    # Уведомляем сотрудников
    target = settings.notify_target
    if target:
        try:
            await message.bot.send_message(
                target,
                f"✉️ Ответ пользователя в обращении №{ticket.number} "
                f"(ID {user.telegram_id}):\n{text or '📎 вложение'}",
            )
        except Exception:  # noqa: BLE001
            pass


@router.callback_query(F.data.startswith("t:close:"))
async def cb_close(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
) -> None:
    number = int(callback.data.split(":")[2])
    ticket = await _load_ticket(session, user, number)
    if ticket is None:
        await callback.answer("Не найдено", show_alert=True)
        return
    await support_service.close_ticket(session, ticket)
    await callback.answer("Обращение закрыто")
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=f"⭐ {i}", callback_data=f"t:rate:{number}:{i}")
                for i in range(1, 6)
            ],
            [
                InlineKeyboardButton(text="🔄 Открыть заново", callback_data=f"t:reopen:{number}"),
                InlineKeyboardButton(text="🏠 Меню", callback_data="m:support"),
            ],
        ]
    )
    await callback.message.answer(
        f"✅ Обращение №{number} закрыто.\n"
        "Оцените качество помощи от 1 до 5:",
        reply_markup=kb,
    )


@router.callback_query(F.data.startswith("t:reopen:"))
async def cb_reopen(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
) -> None:
    number = int(callback.data.split(":")[2])
    ticket = await _load_ticket(session, user, number)
    if ticket is None:
        await callback.answer("Не найдено", show_alert=True)
        return
    ok = await support_service.reopen_ticket(session, ticket)
    if ok:
        await callback.answer("Обращение открыто заново")
        await callback.message.answer(f"🔄 Обращение №{number} открыто заново.")
    else:
        await callback.answer(
            "Повторное открытие возможно только в течение 24 часов",
            show_alert=True,
        )


@router.callback_query(F.data.startswith("t:rate:"))
async def cb_rate(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
) -> None:
    parts = callback.data.split(":")
    number, rating = int(parts[2]), int(parts[3])
    ticket = await _load_ticket(session, user, number)
    if ticket is None:
        await callback.answer("Не найдено", show_alert=True)
        return
    ok = await support_service.set_rating(session, ticket, rating)
    if ok:
        await callback.answer(f"Спасибо за оценку: {rating}/5")
        await callback.message.answer(f"⭐ Спасибо! Оценка {rating}/5 сохранена.")
    else:
        await callback.answer(
            "Оценка доступна только для закрытых обращений", show_alert=True
        )


FAQ_TEXT = (
    "❓ <b>Частые вопросы</b>\n\n"
    "1️⃣ <b>Не пришла подписка</b> — проверьте /start → 💎 Подписки. "
    "Если оплата прошла, а подписки нет — создайте обращение с категорией "
    "«Проблема с оплатой».\n\n"
    "2️⃣ <b>Закончились лимиты</b> — лимиты обновляются каждые 5 часов, "
    "суточные — в 00:00 UTC. См. ⚡ Лимиты.\n\n"
    "3️⃣ <b>Нейросеть не отвечает</b> — подождите или выберите другую "
    "модель в 💬 Общение → 🤖 Модель.\n\n"
    "4️⃣ <b>Как получить бесплатный доступ</b> — акция TRIAL за 9 ⭐ "
    "(однократно для новых пользователей).\n\n"
    "5️⃣ <b>Удаление данных</b> — ⚙️ Настройки → 🗑 Удалить мои данные."
)

GUIDE_TEXT = (
    "📖 <b>Инструкция</b>\n\n"
    "1. Нажмите 💬 Общение и напишите сообщение.\n"
    "2. Выберите модель (🤖 Модель) или оставьте AUTO.\n"
    "3. Отправляйте фото 📷 и документы 📄 прямо в чат.\n"
    "4. Следите за ⚡ Лимитами и 🪙 кредитами в 👤 Профиле.\n"
    "5. Вопросы — через 🛟 Поддержку.\n\n"
    "Команды: /start — меню, /new — новый диалог,\n"
    "/models — выбор модели, /help — справка, /paysupport — оплата."
)


@router.callback_query(F.data == "t:faq")
async def cb_faq(callback: CallbackQuery) -> None:
    await callback.message.answer(FAQ_TEXT, reply_markup=support_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "t:guide")
async def cb_guide(callback: CallbackQuery) -> None:
    await callback.message.answer(GUIDE_TEXT, reply_markup=support_menu_kb())
    await callback.answer()
