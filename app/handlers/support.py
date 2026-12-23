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
from app.services.support_language import text as support_text, categories as support_categories, statuses as support_statuses
from app.services.interface_language import language as interface_language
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
    lang = await interface_language(session, user.telegram_id)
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
    markup = ticket_list_kb(chunk, page, total_pages, lang)
    text = support_text(lang, 'list') + ('' if rows else support_text(lang, 'list_empty'))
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
    lang = await interface_language(session, user.telegram_id)
    number = int(callback.data.split(":")[2])
    ticket = await _load_ticket(session, user, number)
    if ticket is None:
        await callback.answer(support_text(lang, 'not_found'), show_alert=True)
        return
    text = _ticket_text(ticket, lang)
    from datetime import datetime

    reopen = bool(
        ticket.status == "closed"
        and ticket.reopen_until
        and ticket.reopen_until > datetime.utcnow()
    )
    can_rate = ticket.status == "closed" and ticket.rating is None
    markup = ticket_view_kb(number, ticket.status, reopen, can_rate, lang)
    try:
        await callback.message.edit_text(text, reply_markup=markup)
        await callback.answer()
    except TelegramBadRequest as exc:
        if 'not modified' not in str(exc).lower():
            await callback.message.answer(text, reply_markup=markup)
        await callback.answer()


def _ticket_text(ticket, lang: str = 'ru') -> str:
    lines = [
        f"🎫 <b>{support_text(lang, 'ticket')} №{ticket.number}</b>",
        f"{support_text(lang, 'status')}: {support_statuses(lang).get(ticket.status, ticket.status)}",
        f"{support_text(lang, 'category')}: {support_categories(lang).get(ticket.category, ticket.category)}",
        f"{support_text(lang, 'created_label')}: {ticket.created_at:%d.%m.%Y %H:%M} UTC",
        "",
    ]
    for m in ticket.messages:
        if m.author_type == "note":
            continue
        who = support_text(lang, 'you') if m.author_type == "user" else support_text(lang, 'support')
        if m.text:
            lines.append(f"<b>{who}:</b> {m.text}")
        if m.attachment_kind:
            lines.append(f"{who}: 📎 {m.attachment_kind} {m.attachment_name or ''}")
        lines.append("")
    if ticket.rating:
        lines.append(f"⭐ {support_text(lang, 'rating')}: {ticket.rating}/5")
    return "\n".join(lines)


@router.callback_query(F.data.startswith("t:reply:"))
async def cb_reply_start(
    callback: CallbackQuery, state: FSMContext, session: "AsyncSession", user: User
) -> None:
    lang = await interface_language(session, user.telegram_id)
    number = int(callback.data.split(":")[2])
    await state.set_state(SupportStates.reply)
    await state.update_data(reply_to=number, support_language=lang)
    await callback.answer()
    await callback.message.answer(support_text(lang, 'reply_prompt').format(number=number))


@router.message(SupportStates.reply, F.text | F.photo | F.document | F.voice)
async def cb_reply_send(
    message: Message,
    state: FSMContext,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    data = await state.get_data()
    lang = data.get('support_language', 'ru')
    number = data.get("reply_to")
    ticket = await _load_ticket(session, user, int(number))
    if ticket is None:
        await state.clear()
        await message.answer(support_text(lang, 'not_found') + '.')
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
    await message.answer(support_text(lang, 'reply_sent').format(number=ticket.number))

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


async def _replace_support_screen(callback: CallbackQuery, text: str, markup=None) -> None:
    try:
        await callback.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as exc:
        if 'not modified' not in str(exc).lower():
            await callback.message.answer(text, reply_markup=markup)


@router.callback_query(F.data.startswith("t:close:"))
async def cb_close(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
) -> None:
    lang = await interface_language(session, user.telegram_id)
    number = int(callback.data.split(":")[2])
    ticket = await _load_ticket(session, user, number)
    if ticket is None:
        await callback.answer(support_text(lang, 'not_found'), show_alert=True)
        return
    await support_service.close_ticket(session, ticket)
    await callback.answer(support_text(lang, 'closed'))
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=f"⭐ {i}", callback_data=f"t:rate:{number}:{i}")
                for i in range(1, 6)
            ],
            [
                InlineKeyboardButton(text=support_text(lang, 'reopen'), callback_data=f"t:reopen:{number}"),
                InlineKeyboardButton(text=support_text(lang, 'home'), callback_data="m:support"),
            ],
        ]
    )
    await _replace_support_screen(callback, support_text(lang, 'closed_rate').format(number=number), kb)


@router.callback_query(F.data.startswith("t:reopen:"))
async def cb_reopen(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
) -> None:
    lang = await interface_language(session, user.telegram_id)
    number = int(callback.data.split(":")[2])
    ticket = await _load_ticket(session, user, number)
    if ticket is None:
        await callback.answer(support_text(lang, 'not_found'), show_alert=True)
        return
    ok = await support_service.reopen_ticket(session, ticket)
    if ok:
        await callback.answer(support_text(lang, 'reopened'))
        await _replace_support_screen(callback, _ticket_text(ticket, lang), ticket_view_kb(number, ticket.status, False, False, lang))
    else:
        await callback.answer(
            support_text(lang, 'reopen_expired'),
            show_alert=True,
        )


@router.callback_query(F.data.startswith("t:rate:"))
async def cb_rate(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
) -> None:
    lang = await interface_language(session, user.telegram_id)
    parts = callback.data.split(":")
    number, rating = int(parts[2]), int(parts[3])
    ticket = await _load_ticket(session, user, number)
    if ticket is None:
        await callback.answer(support_text(lang, 'not_found'), show_alert=True)
        return
    ok = await support_service.set_rating(session, ticket, rating)
    if ok:
        await callback.answer(support_text(lang, 'rated').format(rating=rating))
        await _replace_support_screen(callback, support_text(lang, 'rating_saved').format(rating=rating), support_menu_kb(lang))
    else:
        await callback.answer(
            support_text(lang, 'rating_unavailable'), show_alert=True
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
    "4️⃣ <b>Пробный доступ</b> — акция TRIAL за 9 ⭐ "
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


FAQ_TRANSLATIONS = {
    'en': ("❓ <b>FAQ</b>\n\n"
           "1️⃣ <b>Subscription missing</b> — check /start → Subscriptions. If payment succeeded but activation did not, create a payment support request.\n\n"
           "2️⃣ <b>Limits exhausted</b> — five-hour limits reset every five hours; daily limits reset at 00:00 UTC. See Limits.\n\n"
           "3️⃣ <b>AI not responding</b> — wait or select another model.\n\n"
           "4️⃣ <b>Trial</b> — TRIAL costs 9 ⭐ and is available once for new users.\n\n"
           "5️⃣ <b>Delete data</b> — Settings → Delete my data."),
    'kk': ("❓ <b>Жиі сұрақтар</b>\n\n"
           "1️⃣ <b>Жазылым келмеді</b> — /start → Жазылымдар бөлімін тексеріңіз. Төлем жасалып, жазылым қосылмаса, төлем бойынша өтініш жасаңыз.\n\n"
           "2️⃣ <b>Лимиттер таусылды</b> — бес сағаттық лимиттер әр 5 сағат сайын, тәуліктік лимиттер 00:00 UTC кезінде жаңарады. Лимиттер бөлімін қараңыз.\n\n"
           "3️⃣ <b>ЖИ жауап бермейді</b> — күтіңіз немесе басқа модель таңдаңыз.\n\n"
           "4️⃣ <b>Сынақ жазылымы</b> — TRIAL 9 ⭐ тұрады және жаңа пайдаланушыға бір рет қолжетімді.\n\n"
           "5️⃣ <b>Деректерді өшіру</b> — Баптаулар → Деректерімді өшіру."),
}
GUIDE_TRANSLATIONS = {
    'en': ("📖 <b>Guide</b>\n\n1. Open Chat and send a message.\n2. Choose a model or use AUTO.\n"
           "3. Send photos and documents directly in the chat.\n4. Check limits and NC in Profile.\n5. Contact Support with questions.\n\n"
           "Commands: /start — menu, /new — new chat, /models — models, /help — help, /paysupport — payments."),
    'kk': ("📖 <b>Нұсқаулық</b>\n\n1. Чатты ашып, хабарлама жіберіңіз.\n2. Модель таңдаңыз немесе AUTO қолданыңыз.\n"
           "3. Фото мен құжаттарды чатқа тікелей жіберіңіз.\n4. Лимиттер мен NC балансын Профильден тексеріңіз.\n5. Сұрақтар үшін Қолдау қызметіне жазыңыз.\n\n"
           "Командалар: /start — мәзір, /new — жаңа диалог, /models — модельдер, /help — көмек, /paysupport — төлемдер."),
}


@router.callback_query(F.data == "t:faq")
async def cb_faq(callback: CallbackQuery, session: "AsyncSession", user: User) -> None:
    lang = await interface_language(session, user.telegram_id)
    await _replace_support_screen(callback, FAQ_TRANSLATIONS.get(lang, FAQ_TEXT), support_menu_kb(lang))
    await callback.answer()


@router.callback_query(F.data == "t:guide")
async def cb_guide(callback: CallbackQuery, session: "AsyncSession", user: User) -> None:
    lang = await interface_language(session, user.telegram_id)
    await _replace_support_screen(callback, GUIDE_TRANSLATIONS.get(lang, GUIDE_TEXT), support_menu_kb(lang))
    await callback.answer()
