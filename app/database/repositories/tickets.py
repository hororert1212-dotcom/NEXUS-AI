"""Репозиторий обращений поддержки."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Optional, Sequence

from sqlalchemy import func, select, update

from app.database.models import (
    SupportTicket,
    TicketAuthor,
    TicketMessage,
    TicketStatus,
)

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

# Статусы, в которых заявку можно принять
ACCEPTABLE_STATUSES = (TicketStatus.NEW.value, TicketStatus.TRANSFERRED.value)


async def next_number(session: "AsyncSession") -> int:
    """Уникальный номер заявки (начинается с 1001)."""
    max_no = (
        await session.execute(select(func.max(SupportTicket.number)))
    ).scalar()
    return int(max_no or 1000) + 1


async def create_ticket(
    session: "AsyncSession",
    user_id: int,
    category: str,
    description: str,
    attachments: Optional[Sequence[dict]] = None,
) -> SupportTicket:
    ticket = SupportTicket(
        number=await next_number(session),
        user_id=user_id,
        category=category,
        description=description,
        status=TicketStatus.NEW.value,
        user_last_msg_at=datetime.utcnow(),
        created_at=datetime.utcnow(),
    )
    session.add(ticket)
    await session.flush()
    # Первое сообщение — описание с вложениями
    first = attachments[0] if attachments else None
    session.add(
        TicketMessage(
            ticket_id=ticket.id,
            author_type=TicketAuthor.USER.value,
            author_id=user_id,
            text=description,
            attachment_kind=(first or {}).get("kind"),
            attachment_file_id=(first or {}).get("file_id"),
            attachment_name=(first or {}).get("name"),
            created_at=datetime.utcnow(),
        )
    )
    # Остальные вложения — отдельными сообщениями
    for att in list(attachments or [])[1:]:
        session.add(
            TicketMessage(
                ticket_id=ticket.id,
                author_type=TicketAuthor.USER.value,
                author_id=user_id,
                text=None,
                attachment_kind=att.get("kind"),
                attachment_file_id=att.get("file_id"),
                attachment_name=att.get("name"),
                created_at=datetime.utcnow(),
            )
        )
    await session.flush()
    return ticket


async def get_by_number(
    session: "AsyncSession", number: int
) -> Optional[SupportTicket]:
    stmt = select(SupportTicket).where(SupportTicket.number == number)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_by_id(
    session: "AsyncSession", ticket_id: int
) -> Optional[SupportTicket]:
    return await session.get(SupportTicket, ticket_id)


async def list_user_tickets(
    session: "AsyncSession", user_id: int, offset: int = 0, limit: int = 5
) -> list[SupportTicket]:
    stmt = (
        select(SupportTicket)
        .where(SupportTicket.user_id == user_id)
        .order_by(SupportTicket.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars())


async def list_open_tickets(
    session: "AsyncSession", offset: int = 0, limit: int = 8
) -> list[SupportTicket]:
    open_statuses = [
        TicketStatus.NEW.value,
        TicketStatus.ACCEPTED.value,
        TicketStatus.IN_PROGRESS.value,
        TicketStatus.WAITING_USER.value,
        TicketStatus.TRANSFERRED.value,
    ]
    stmt = (
        select(SupportTicket)
        .where(SupportTicket.status.in_(open_statuses))
        .order_by(SupportTicket.created_at.asc())
        .offset(offset)
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars())


async def count_open_tickets(session: "AsyncSession") -> int:
    open_statuses = [
        TicketStatus.NEW.value,
        TicketStatus.ACCEPTED.value,
        TicketStatus.IN_PROGRESS.value,
        TicketStatus.WAITING_USER.value,
        TicketStatus.TRANSFERRED.value,
    ]
    stmt = select(func.count(SupportTicket.id)).where(
        SupportTicket.status.in_(open_statuses)
    )
    return int((await session.execute(stmt)).scalar() or 0)


async def count_new_tickets(session: "AsyncSession") -> int:
    stmt = select(func.count(SupportTicket.id)).where(
        SupportTicket.status == TicketStatus.NEW.value
    )
    return int((await session.execute(stmt)).scalar() or 0)


async def try_accept(
    session: "AsyncSession", ticket_id: int, staff_id: int
) -> bool:
    """Атомарное принятие заявки: запрещает двойное принятие.

    UPDATE ... WHERE status IN (new, transferred) — при гонке выигрывает один.
    """
    result = await session.execute(
        update(SupportTicket)
        .where(
            SupportTicket.id == ticket_id,
            SupportTicket.status.in_(list(ACCEPTABLE_STATUSES)),
        )
        .values(
            status=TicketStatus.ACCEPTED.value,
            assignee_id=staff_id,
            updated_at=datetime.utcnow(),
        )
    )
    await session.flush()
    return bool(result.rowcount)


async def set_status(
    session: "AsyncSession",
    ticket_id: int,
    status: str,
    assignee_id: Optional[int] = None,
    **values,
) -> None:
    payload = {"status": status, "updated_at": datetime.utcnow()}
    if assignee_id is not None:
        payload["assignee_id"] = assignee_id
    payload.update(values)
    await session.execute(
        update(SupportTicket)
        .where(SupportTicket.id == ticket_id)
        .values(**payload)
    )
    await session.flush()


async def add_message(
    session: "AsyncSession",
    ticket_id: int,
    author_type: str,
    author_id: Optional[int],
    text: Optional[str] = None,
    attachment_kind: Optional[str] = None,
    attachment_file_id: Optional[str] = None,
    attachment_name: Optional[str] = None,
) -> TicketMessage:
    now = datetime.utcnow()
    msg = TicketMessage(
        ticket_id=ticket_id,
        author_type=author_type,
        author_id=author_id,
        text=text,
        attachment_kind=attachment_kind,
        attachment_file_id=attachment_file_id,
        attachment_name=attachment_name,
        created_at=now,
    )
    session.add(msg)
    if author_type == TicketAuthor.USER.value:
        await session.execute(
            update(SupportTicket)
            .where(SupportTicket.id == ticket_id)
            .values(user_last_msg_at=now, updated_at=now)
        )
    else:
        await session.execute(
            update(SupportTicket)
            .where(SupportTicket.id == ticket_id)
            .values(staff_last_reply_at=now, updated_at=now)
        )
    await session.flush()
    return msg


async def count_user_open_tickets(session: "AsyncSession", user_id: int) -> int:
    open_statuses = [
        TicketStatus.NEW.value,
        TicketStatus.ACCEPTED.value,
        TicketStatus.IN_PROGRESS.value,
        TicketStatus.WAITING_USER.value,
        TicketStatus.TRANSFERRED.value,
    ]
    stmt = select(func.count(SupportTicket.id)).where(
        SupportTicket.user_id == user_id,
        SupportTicket.status.in_(open_statuses),
    )
    return int((await session.execute(stmt)).scalar() or 0)


async def last_ticket_created_at(
    session: "AsyncSession", user_id: int
) -> Optional[datetime]:
    stmt = (
        select(func.max(SupportTicket.created_at))
        .where(SupportTicket.user_id == user_id)
    )
    return (await session.execute(stmt)).scalar_one_or_none()
