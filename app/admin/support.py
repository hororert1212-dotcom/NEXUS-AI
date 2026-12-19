"""Поддержка в админ-панели: приём, ответы, закрытие заявок."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Optional

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.config import Settings
from app.core.permissions import Permission
from app.database.models import TicketStatus, User
from app.keyboards.admin import ticket_admin_kb, tickets_kb
from app.admin.common import admin_edit, ensure_admin, log_action, page_total
from app.services import support as support_service
from app.services.support import CATEGORY_LABELS, STATUS_LABELS
from app.states import AdminStates
from app.utils.text import truncate

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="admin_support")

PAGE_SIZE = 8


@router.callback_query(F.data.startswith("a:tickets"))
async def cb_tickets(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.HANDLE_TICKETS) is None:
        return
    parts = callback.data.split(":")
    page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0

    from app.database.repositories import tickets as tickets_repo

    open_tickets = await tickets_repo.list_open_tickets(session, offset=0, limit=100)
    total = len(open_tickets)
    total_pages = page_total(total, PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = open_tickets[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]

    rows = [
        (t.number, truncate(t.description.replace("\n", " "), 24), t.status)
        for t in chunk
    ]
    new_count = await tickets_repo.count_new_tickets(session)
    text = (
        f"🛟 Обращения\n\nОткрытых: {total} · Новых: {new_count}\n"
        f"Страница {page + 1}/{total_pages}"
    )
    await admin_edit(callback, text, tickets_kb(rows, page, total_pages), parse_html=False)


async def _load(session, number: int):  # noqa: ANN001
    from app.database.repositories import tickets as tickets_repo

    return await tickets_repo.get_by_number(session, number)


def _ticket_full_text(ticket, target_user: Optional[User]) -> str:
    """Полный текст заявки (plain text — безопасно для любого контента)."""
    brief = support_service.format_ticket_brief(ticket, target_user)
    lines = [brief, "", "Переписка:"]
    for m in ticket.messages:
        if m.author_type == "note":
            lines.append(f"📝 [заметка] {truncate(m.text or '', 300)}")
            continue
        who = "Пользователь" if m.author_type == "user" else "Сотрудник"
        if m.text:
            lines.append(f"{who}: {truncate(m.text, 700)}")
        if m.attachment_kind:
            lines.append(f"{who}: 📎 {m.attachment_kind} {m.attachment_name or ''}")
    if ticket.assignee_id:
        lines.append(f"\nЗакреплена за: ID {ticket.assignee_id}")
    if ticket.rating:
        lines.append(f"Оценка пользователя: {ticket.rating}/5")
    return "\n".join(lines)


async def _refresh_ticket_view(
    callback: CallbackQuery, session, number: int  # noqa: ANN001
) -> None:
    ticket = await _load(session, number)
    if ticket is None:
        return
    target_user = await session.get(User, ticket.user_id)
    text = _ticket_full_text(ticket, target_user)
    markup = ticket_admin_kb(number, ticket.status, ticket.assignee_id is not None)
    await admin_edit(callback, text, markup, parse_html=False)


@router.callback_query(F.data.startswith("a:t:"))
async def cb_ticket_actions(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    """Единый маршрутизатор действий с заявкой: a:t:<num>[:действие]."""
    if await ensure_admin(callback, user, settings, Permission.HANDLE_TICKETS) is None:
        return
    parts = callback.data.split(":")
    try:
        number = int(parts[2])
    except (IndexError, ValueError):
        return
    action = parts[3] if len(parts) > 3 else None

    ticket = await _load(session, number)
    if ticket is None:
        await callback.answer("Обращение не найдено", show_alert=True)
        return

    if action is None:
        target_user = await session.get(User, ticket.user_id)
        text = _ticket_full_text(ticket, target_user)
        markup = ticket_admin_kb(
            number, ticket.status, ticket.assignee_id is not None
        )
        await admin_edit(callback, text, markup, parse_html=False)
        return

    if action == "accept":
        ok = await support_service.accept_ticket(session, ticket.id, user.telegram_id)
        if not ok:
            await callback.answer(
                "Заявка уже принята другим сотрудником", show_alert=True
            )
            return
        await log_action(
            session, user, settings, "ticket_accept", "ticket", str(number), None
        )
        await callback.answer("Заявка принята", show_alert=True)
        await _refresh_ticket_view(callback, session, number)
        return

    if action == "reply":
        await state.clear()
        await state.set_state(AdminStates.user_message)
        await state.update_data(admin_reply_to=number)
        await callback.answer()
        await callback.message.answer(f"✉️ Ответ в обращение №{number}:")
        return

    if action == "note":
        await state.clear()
        await state.set_state(AdminStates.user_message)
        await state.update_data(admin_note_to=number)
        await callback.answer()
        await callback.message.answer(
            f"📝 Внутренняя заметка к №{number} (видна только сотрудникам):"
        )
        return

    if action == "transfer":
        from sqlalchemy import select

        from app.core.permissions import STAFF_ROLES

        staff_ids = (
            (
                await session.execute(
                    select(User.telegram_id).where(
                        User.role.in_([r.value for r in STAFF_ROLES]),
                        User.telegram_id != user.telegram_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        if not staff_ids:
            await callback.answer("Нет других сотрудников", show_alert=True)
            return
        new_assignee = int(staff_ids[0])
        from app.database.repositories import tickets as tickets_repo

        await tickets_repo.set_status(
            session,
            ticket.id,
            TicketStatus.TRANSFERRED.value,
            assignee_id=new_assignee,
        )
        await log_action(
            session, user, settings, "ticket_transfer", "ticket",
            str(number), f"to={new_assignee}",
        )
        await session.commit()
        await callback.answer(f"Передана сотруднику {new_assignee}", show_alert=True)
        await _refresh_ticket_view(callback, session, number)
        return

    if action in {"reject", "resolve"}:
        from app.database.repositories import tickets as tickets_repo

        now = datetime.utcnow()
        if action == "reject":
            await tickets_repo.set_status(
                session, ticket.id, TicketStatus.REJECTED.value
            )
            await _notify_user(
                callback, ticket,
                "Ваше обращение отклонено сотрудником поддержки.",
            )
        else:
            await tickets_repo.set_status(
                session, ticket.id, TicketStatus.CLOSED.value,
                closed_at=now, reopen_until=now + timedelta(hours=24),
            )
            await _notify_user(
                callback, ticket,
                "✅ Ваше обращение решено и закрыто.\n"
                "Если вопрос остался — откройте его заново в течение 24 часов "
                "или оцените помощь ⭐.",
            )
        await log_action(
            session, user, settings, f"ticket_{action}", "ticket",
            str(number), None,
        )
        await session.commit()
        await callback.answer(
            "Отклонено" if action == "reject" else "Закрыто", show_alert=True
        )
        await _refresh_ticket_view(callback, session, number)
        return

    if action == "profile":
        from app.admin.users import _show_card

        target = await session.get(User, ticket.user_id)
        if target is None:
            await callback.answer("Пользователь не найден", show_alert=True)
            return
        if await ensure_admin(
            callback, user, settings, Permission.MANAGE_USERS
        ) is None:
            return
        await _show_card(callback, session, target, user, settings)
        return

    if action == "files":
        files = [m for m in ticket.messages if m.attachment_file_id]
        if not files:
            await callback.answer("Вложений нет", show_alert=True)
            return
        await callback.answer()
        for m in files[:10]:
            kind = m.attachment_kind or "document"
            try:
                if kind == "photo":
                    await callback.message.answer_photo(m.attachment_file_id)
                elif kind == "video":
                    await callback.message.answer_video(m.attachment_file_id)
                elif kind == "voice":
                    await callback.message.answer_voice(m.attachment_file_id)
                else:
                    await callback.message.answer_document(
                        m.attachment_file_id, caption=m.attachment_name or None
                    )
            except Exception:  # noqa: BLE001
                logger.warning("Не удалось отправить вложение")
        return

    await callback.answer("Неизвестное действие", show_alert=True)


async def _notify_user(callback: CallbackQuery, ticket, text: str) -> None:
    try:
        await callback.bot.send_message(
            ticket.user_id,
            f"🛟 Обращение №{ticket.number}:\n\n{text}",
        )
    except Exception:  # noqa: BLE001
        logger.warning("Не удалось уведомить пользователя %s", ticket.user_id)


# ---------------------------------------------------------------------------
# Единый обработчик текста в состоянии AdminStates.user_message:
# ответ в заявку / внутренняя заметка / личное сообщение пользователю.
# ---------------------------------------------------------------------------


@router.message(AdminStates.user_message, F.text)
async def on_admin_state_text(
    message: Message,
    state: FSMContext,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    data = await state.get_data()
    await state.clear()

    # 1) Ответ в заявку
    if data.get("admin_reply_to"):
        number = int(data["admin_reply_to"])
        ticket = await _load(session, number)
        if ticket is None:
            await message.answer("Обращение не найдено.")
            return
        await support_service.reply_from_staff(
            session, ticket, user.telegram_id, text=message.text
        )
        await log_action(
            session, user, settings, "ticket_reply", "ticket", str(number), None
        )
        await _notify_user(message, ticket, message.text or "")
        await message.answer(
            f"✅ Ответ отправлен в обращение №{number}.",
            reply_markup=ticket_admin_kb(number, ticket.status, True),
        )
        return

    # 2) Внутренняя заметка
    if data.get("admin_note_to"):
        number = int(data["admin_note_to"])
        ticket = await _load(session, number)
        if ticket is None:
            await message.answer("Обращение не найдено.")
            return
        await support_service.reply_from_staff(
            session, ticket, user.telegram_id, text=message.text, note=True
        )
        await log_action(
            session, user, settings, "ticket_note", "ticket", str(number), None
        )
        await message.answer(f"📝 Заметка добавлена к №{number}.")
        return

    # 3) Личное сообщение пользователю
    if data.get("msg_to"):
        target = await session.get(User, int(data["msg_to"]))
        if target is None:
            await message.answer("Пользователь не найден.")
            return
        try:
            await message.bot.send_message(
                target.telegram_id,
                f"📩 Сообщение от администрации NEXUS AI:\n\n{message.text}",
            )
            await message.answer("✅ Отправлено.")
        except Exception:  # noqa: BLE001
            await message.answer(
                "❌ Не удалось отправить (пользователь не запускал бота?)."
            )
        await log_action(
            session, user, settings, "user_message", "user",
            str(data["msg_to"]), (message.text or "")[:200],
        )
        return

    await message.answer("Состояние сброшено. Откройте раздел заново.")
