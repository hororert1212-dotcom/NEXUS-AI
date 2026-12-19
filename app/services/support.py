"""Сервис технической поддержки: тикеты, переписка, статусы."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Optional, Sequence

from sqlalchemy import select

from app.config import Settings, get_settings
from app.database.models import (
    SupportTicket,
    TicketAuthor,
    TicketStatus,
    User,
)
from app.database.repositories import tickets as tickets_repo

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

# Сколько секунд между созданиями заявок (анти-спам)
CREATION_COOLDOWN_S = 60

CATEGORY_LABELS: dict[str, str] = {
    "payment": "💳 Проблема с оплатой",
    "subscription": "💎 Проблема с подпиской",
    "ai_error": "🤖 Ошибка нейросети",
    "generation_error": "🎨 Ошибка генерации",
    "app_error": "🐞 Ошибка приложения",
    "proposal": "💡 Предложение",
    "block_appeal": "🛡 Обжалование блокировки",
    "other": "❓ Другое",
}

STATUS_LABELS: dict[str, str] = {
    "new": "🆕 Новая",
    "accepted": "✅ Принята",
    "in_progress": "🔧 В работе",
    "waiting_user": "⏳ Ожидание ответа",
    "transferred": "🔄 Передана",
    "resolved": "☑️ Решена",
    "rejected": "❌ Отклонена",
    "closed": "📌 Закрыта",
}


class SpamLimited(Exception):
    """Превышен лимит создания обращений."""


async def create_ticket(
    session: "AsyncSession",
    user: User,
    category: str,
    description: str,
    attachments: Optional[Sequence[dict]] = None,
    settings: Optional[Settings] = None,
) -> SupportTicket:
    """Создаёт обращение с проверкой анти-спам лимитов."""
    settings = settings or get_settings()
    if category not in CATEGORY_LABELS:
        raise ValueError("Неизвестная категория")
    if not (description or "").strip():
        raise ValueError("Описание не может быть пустым")

    # Анти-спам: не чаще раза в минуту
    last = await tickets_repo.last_ticket_created_at(
        session, user.telegram_id
    )
    if last is not None and (datetime.utcnow() - last).total_seconds() < CREATION_COOLDOWN_S:
        raise SpamLimited("Слишком часто — подождите минуту перед новым обращением")

    # Не более N открытых заявок в сутки
    open_count = await tickets_repo.count_user_open_tickets(session, user.telegram_id)
    if open_count >= settings.support_max_open_per_day:
        raise SpamLimited(
            f"У вас уже {open_count} открытых обращений "
            f"(лимит {settings.support_max_open_per_day})"
        )

    ticket = await tickets_repo.create_ticket(
        session, user.telegram_id, category, description.strip(), attachments
    )
    await session.commit()
    return ticket


async def reply_from_user(
    session: "AsyncSession",
    ticket: SupportTicket,
    user: User,
    text: Optional[str] = None,
    attachment: Optional[dict] = None,
) -> None:
    """Пользователь отвечает в открытую заявку."""
    await tickets_repo.add_message(
        session,
        ticket.id,
        TicketAuthor.USER.value,
        user.telegram_id,
        text=text,
        attachment_kind=(attachment or {}).get("kind"),
        attachment_file_id=(attachment or {}).get("file_id"),
        attachment_name=(attachment or {}).get("name"),
    )
    # Ответ пользователя возвращает заявку в работу
    if ticket.status in {TicketStatus.WAITING_USER.value, TicketStatus.CLOSED.value}:
        if ticket.status == TicketStatus.WAITING_USER.value:
            await tickets_repo.set_status(session, ticket.id, TicketStatus.IN_PROGRESS.value)
    await session.commit()


async def reply_from_staff(
    session: "AsyncSession",
    ticket: SupportTicket,
    staff_id: int,
    text: Optional[str] = None,
    attachment: Optional[dict] = None,
    note: bool = False,
) -> None:
    """Ответ сотрудника или внутренняя заметка."""
    author_type = TicketAuthor.NOTE.value if note else TicketAuthor.STAFF.value
    await tickets_repo.add_message(
        session,
        ticket.id,
        author_type,
        staff_id,
        text=text,
        attachment_kind=(attachment or {}).get("kind"),
        attachment_file_id=(attachment or {}).get("file_id"),
        attachment_name=(attachment or {}).get("name"),
    )
    if not note and ticket.status in {
        TicketStatus.ACCEPTED.value,
        TicketStatus.NEW.value,
    }:
        await tickets_repo.set_status(session, ticket.id, TicketStatus.IN_PROGRESS.value)
    await session.commit()


async def close_ticket(
    session: "AsyncSession",
    ticket: SupportTicket,
    by_staff: bool = False,
) -> None:
    """Закрытие: открывается окно повторного открытия 24 часа."""
    now = datetime.utcnow()
    await tickets_repo.set_status(
        session,
        ticket.id,
        TicketStatus.CLOSED.value,
        closed_at=now,
        reopen_until=now + timedelta(hours=24),
    )
    await session.commit()


async def reopen_ticket(session: "AsyncSession", ticket: SupportTicket) -> bool:
    """Повторное открытие в течение 24 часов после закрытия."""
    if ticket.reopen_until is None or ticket.reopen_until < datetime.utcnow():
        return False
    await tickets_repo.set_status(
        session, ticket.id, TicketStatus.IN_PROGRESS.value, reopen_until=None
    )
    await session.commit()
    return True


async def set_rating(
    session: "AsyncSession", ticket: SupportTicket, rating: int
) -> bool:
    if not 1 <= rating <= 5:
        return False
    if ticket.status != TicketStatus.CLOSED.value:
        return False
    await tickets_repo.set_status(session, ticket.id, TicketStatus.CLOSED.value, rating=rating)
    await session.commit()
    return True


async def accept_ticket(
    session: "AsyncSession", ticket_id: int, staff_id: int
) -> bool:
    """Атомарное принятие (защита от двойного принятия)."""
    ok = await tickets_repo.try_accept(session, ticket_id, staff_id)
    if ok:
        await session.commit()
    return ok


async def stale_tickets(
    session: "AsyncSession", settings: Optional[Settings] = None
) -> list[SupportTicket]:
    """Заявки без ответа сотрудника дольше норматива."""
    settings = settings or get_settings()
    cutoff = datetime.utcnow() - timedelta(hours=settings.support_stale_hours)
    open_statuses = [
        TicketStatus.ACCEPTED.value,
        TicketStatus.IN_PROGRESS.value,
        TicketStatus.WAITING_USER.value,
    ]
    stmt = select(SupportTicket).where(
        SupportTicket.status.in_(open_statuses),
        SupportTicket.created_at < cutoff,
        (
            (SupportTicket.staff_last_reply_at.is_(None))
            | (SupportTicket.staff_last_reply_at < cutoff)
        ),
    ).order_by(SupportTicket.created_at.asc()).limit(10)
    return list((await session.execute(stmt)).scalars())


def format_ticket_brief(ticket: SupportTicket, user: Optional[User] = None) -> str:
    """Краткая карточка заявки для администратора."""
    lines = [
        f"🎫 Обращение №{ticket.number}",
        f"Статус: {STATUS_LABELS.get(ticket.status, ticket.status)}",
        f"Категория: {CATEGORY_LABELS.get(ticket.category, ticket.category)}",
    ]
    if user is not None:
        name = user.first_name or user.username or "—"
        lines.append(f"Пользователь: {name} (ID {user.telegram_id})")
        if user.username:
            lines.append(f"Username: @{user.username}")
        lines.append(f"Подписка: {user.plan.upper()}")
    lines.append(f"Создано: {ticket.created_at:%d.%m.%Y %H:%M} UTC")
    desc = (ticket.description or "").replace("\n", " ")
    if len(desc) > 300:
        desc = desc[:300] + "…"
    lines.append(f"Описание: {desc}")
    return "\n".join(lines)
