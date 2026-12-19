"""Тесты системы поддержки (п. 15–19 чек-листа)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.services import support as support_service


async def _bypass_cooldown(session, ticket) -> None:
    """Сдвигает время создания, чтобы обойти анти-спам паузу в тестах."""
    ticket.created_at = datetime.utcnow() - timedelta(minutes=2)
    await session.flush()


async def _messages(session, ticket_id: int):
    from sqlalchemy import select

    from app.database.models import TicketMessage

    stmt = (
        select(TicketMessage)
        .where(TicketMessage.ticket_id == ticket_id)
        .order_by(TicketMessage.id)
    )
    return list((await session.execute(stmt)).scalars())


async def test_create_ticket(session, user_factory, settings):
    """15. Создание заявки с уникальным номером."""
    user = await user_factory(user_id=1400)
    ticket = await support_service.create_ticket(
        session, user, "payment", "Оплата не прошла", settings=settings
    )
    assert ticket.number >= 1001
    assert ticket.status == "new"
    assert ticket.description == "Оплата не прошла"
    msgs = await _messages(session, ticket.id)
    assert len(msgs) == 1
    assert msgs[0].author_type == "user"

    # Обходим паузу и создаём вторую заявку
    await _bypass_cooldown(session, ticket)
    ticket2 = await support_service.create_ticket(
        session, user, "other", "Второй вопрос", settings=settings
    )
    assert ticket2.number != ticket.number  # номера уникальны


async def test_spam_limits(session, user_factory, settings):
    """Ограничения от спама: пауза и лимит открытых заявок."""
    user = await user_factory(user_id=1401)
    t1 = await support_service.create_ticket(
        session, user, "other", "Первая", settings=settings
    )
    # Сразу вторая — пауза 60 секунд
    with pytest.raises(support_service.SpamLimited):
        await support_service.create_ticket(
            session, user, "other", "Вторая", settings=settings
        )

    # Набираем лимит открытых (по умолчанию 3)
    await _bypass_cooldown(session, t1)
    t2 = await support_service.create_ticket(
        session, user, "other", "Вторая", settings=settings
    )
    await _bypass_cooldown(session, t2)
    t3 = await support_service.create_ticket(
        session, user, "other", "Третья", settings=settings
    )
    await _bypass_cooldown(session, t3)
    with pytest.raises(support_service.SpamLimited):
        await support_service.create_ticket(
            session, user, "other", "Четвёртая", settings=settings
        )


async def test_admin_accept_atomic(session, user_factory, settings):
    """16–17. Приём заявки и запрет двойного принятия."""
    user = await user_factory(user_id=1402)
    staff1 = await user_factory(user_id=1403, role="support")
    staff2 = await user_factory(user_id=1404, role="support")
    ticket = await support_service.create_ticket(
        session, user, "ai_error", "Модель не отвечает", settings=settings
    )

    ok1 = await support_service.accept_ticket(session, ticket.id, staff1.telegram_id)
    ok2 = await support_service.accept_ticket(session, ticket.id, staff2.telegram_id)

    assert ok1 is True
    assert ok2 is False  # второй сотрудник не может принять

    await session.refresh(ticket)
    assert ticket.status == "accepted"
    assert ticket.assignee_id == staff1.telegram_id


async def test_user_staff_dialogue(session, user_factory, settings):
    """18. Переписка пользователя и поддержки."""
    user = await user_factory(user_id=1405)
    staff = await user_factory(user_id=1406, role="support")
    ticket = await support_service.create_ticket(
        session, user, "app_error", "Ошибка при запуске", settings=settings
    )

    await support_service.accept_ticket(session, ticket.id, staff.telegram_id)
    await support_service.reply_from_staff(
        session, ticket, staff.telegram_id, text="Здравствуйте, уточните детали."
    )
    await support_service.reply_from_user(session, ticket, user, text="Вот скриншот")

    msgs = await _messages(session, ticket.id)
    texts = [m.text for m in msgs]
    assert "Ошибка при запуске" in texts
    assert "Здравствуйте, уточните детали." in texts
    assert "Вот скриншот" in texts
    # Статус после ответа сотрудника — в работе
    await session.refresh(ticket)
    assert ticket.status == "in_progress"


async def test_close_rate_reopen(session, user_factory, settings):
    """19. Закрытие, оценка, повторное открытие в течение 24 часов."""
    user = await user_factory(user_id=1407)
    ticket = await support_service.create_ticket(
        session, user, "other", "Вопрос решён", settings=settings
    )

    await support_service.close_ticket(session, ticket)
    await session.refresh(ticket)
    assert ticket.status == "closed"
    assert ticket.reopen_until is not None
    assert ticket.reopen_until > datetime.utcnow()

    # Оценка
    ok = await support_service.set_rating(session, ticket, 5)
    await session.refresh(ticket)
    assert ok is True
    assert ticket.rating == 5

    # Оценка вне диапазона — отказ
    assert await support_service.set_rating(session, ticket, 9) is False

    # Повторное открытие
    reopened = await support_service.reopen_ticket(session, ticket)
    await session.refresh(ticket)
    assert reopened is True
    assert ticket.status == "in_progress"

    # Через 25 часов окно закрыто
    ticket.status = "closed"
    ticket.reopen_until = datetime.utcnow() - timedelta(hours=1)
    await session.flush()
    assert await support_service.reopen_ticket(session, ticket) is False


async def test_internal_note_hidden_from_user(session, user_factory, settings):
    """Внутренние заметки не видны пользователю."""
    from app.database.repositories import tickets as tickets_repo

    user = await user_factory(user_id=1408)
    staff = await user_factory(user_id=1409, role="support")
    ticket = await support_service.create_ticket(
        session, user, "other", "Заявка", settings=settings
    )
    await support_service.reply_from_staff(
        session, ticket, staff.telegram_id, text="внутреннее", note=True
    )

    from app.database.models import TicketAuthor
    from sqlalchemy.orm.attributes import set_committed_value

    msgs = await _messages(session, ticket.id)
    notes = [m for m in msgs if m.author_type == TicketAuthor.NOTE.value]
    assert len(notes) == 1
    # Подкладываем загруженную коллекцию без ленивой загрузки (async-сессия)
    set_committed_value(ticket, "messages", msgs)

    # Код отображения исключает заметки
    from app.handlers.support import _ticket_text

    text = _ticket_text(ticket)
    assert "внутреннее" not in text
