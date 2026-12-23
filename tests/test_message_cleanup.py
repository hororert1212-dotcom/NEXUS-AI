"""Автоудаление: только фиктивные вызовы Telegram и временная БД."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Chat, Message
from sqlalchemy import select

from app.database.models import PendingBotMessageDeletion
from app.database.session import create_session
from app.services import message_cleanup as cleanup


@pytest.mark.parametrize('text,seconds', [('1 сек', 1), ('30 секунд', 30), ('5 мин', 300),
                                        ('2 часа', 7200), ('47 ч', 169200), ('0', 0), ('выкл', 0)])
def test_parse_interval(text, seconds):
    assert cleanup.parse_interval(text) == seconds


@pytest.mark.parametrize('text', ['-1 сек', '48 часов', '0 сек', '1 день', 'abc', '1.5 ч', '99999999 ч'])
def test_invalid_interval(text):
    with pytest.raises(ValueError):
        cleanup.parse_interval(text)


def telegram_message(chat_id, chat_type, message_id, age=0):
    return Message(message_id=message_id, date=datetime.now(timezone.utc) - timedelta(seconds=age),
                   chat=Chat(id=chat_id, type=chat_type), text='секретный текст')


async def test_only_bot_outgoing_supported_messages_are_queued(db):
    service = cleanup.MessageCleanup()
    bot = SimpleNamespace()
    m1 = telegram_message(123, 'private', 11)
    m2 = telegram_message(-123, 'supergroup', 12)
    m3 = telegram_message(-999, 'channel', 13)
    make_request = AsyncMock(side_effect=[m1, [m2, m3], m1, m1])
    service.interval = 60
    await service.middleware(make_request, bot, SimpleNamespace(__api_method__='sendMessage'))
    await service.middleware(make_request, bot, SimpleNamespace(__api_method__='sendMediaGroup'))
    await service.middleware(make_request, bot, SimpleNamespace(__api_method__='sendInvoice'))
    await service.middleware(make_request, bot, SimpleNamespace(__api_method__='sendMessage', business_connection_id='business'))
    await service._persist_queue()
    async with create_session() as s:
        rows = (await s.execute(select(PendingBotMessageDeletion).order_by(PendingBotMessageDeletion.id))).scalars().all()
        assert [(x.chat_id, x.message_id) for x in rows] == [(123, 11), (-123, 12)]
        assert all(x.delete_after - x.sent_at == timedelta(seconds=60) for x in rows)
        assert not hasattr(rows[0], 'text')


async def test_due_persists_and_deletes_after_restart(db):
    first = cleanup.MessageCleanup()
    first.interval = 1
    message = telegram_message(-222, 'group', 55, age=5)
    await first.middleware(AsyncMock(return_value=message), None, SimpleNamespace(__api_method__='sendMessage'))
    await first._persist_queue()
    # Новая копия сервиса читает уже сохранённые сроки из БД.
    second = cleanup.MessageCleanup()
    second.interval = 1
    bot = SimpleNamespace(delete_message=AsyncMock(return_value=True))
    await second._delete_due(bot)
    bot.delete_message.assert_awaited_once_with(-222, 55)
    async with create_session() as s:
        assert (await s.execute(select(PendingBotMessageDeletion))).scalars().all() == []


async def test_disabled_cancels_queued_and_persisted_without_touching_messages(db):
    service = cleanup.MessageCleanup()
    service.interval = 10
    for mid in (1, 2):
        msg = telegram_message(123, 'private', mid)
        await service.middleware(AsyncMock(return_value=msg), None, SimpleNamespace(__api_method__='sendMessage'))
        if mid == 1:
            await service._persist_queue()
    await service.configure(0)
    assert service.interval == 0
    await service._persist_queue()
    assert service.queue.empty()
    bot = SimpleNamespace(delete_message=AsyncMock())
    await service._delete_due(bot)
    bot.delete_message.assert_not_awaited()
    async with create_session() as s:
        assert (await s.execute(select(PendingBotMessageDeletion))).scalars().all() == []


async def test_errors_and_expired_messages_are_not_claimed_deleted(db):
    service = cleanup.MessageCleanup()
    now = datetime.utcnow()
    async with create_session() as s:
        s.add_all([PendingBotMessageDeletion(chat_id=1, message_id=1, sent_at=now - timedelta(minutes=1), delete_after=now),
                   PendingBotMessageDeletion(chat_id=1, message_id=2, sent_at=now - timedelta(hours=49), delete_after=now)])
        await s.commit()
    bot = SimpleNamespace(delete_message=AsyncMock(side_effect=TelegramBadRequest(method=SimpleNamespace(), message='not found')))
    await service._delete_due(bot)
    bot.delete_message.assert_awaited_once_with(1, 1)
    async with create_session() as s:
        assert not (await s.execute(select(PendingBotMessageDeletion))).scalars().all()


async def test_settings_owner_only_and_persist_without_payment_changes(session, user_factory, settings, monkeypatch):
    from app.admin.settings import cb_set_autodelete, on_autodelete_interval
    from app.services import settings_service
    owner = await user_factory(user_id=settings.owner_id)
    other = await user_factory(user_id=84444, role='admin')
    state = SimpleNamespace(set_state=AsyncMock(), clear=AsyncMock())
    cb = SimpleNamespace(message=SimpleNamespace(chat=SimpleNamespace(type='private'), answer=AsyncMock()), answer=AsyncMock())
    await cb_set_autodelete(cb, other, settings, state)
    state.set_state.assert_not_awaited()
    await cb_set_autodelete(cb, owner, settings, state)
    state.set_state.assert_awaited_once()
    service = SimpleNamespace(configure=AsyncMock())
    monkeypatch.setattr(cleanup, 'manager', service)
    await settings_service.set_value(session, 'payments_enabled', True)
    msg = SimpleNamespace(text='2 мин', chat=SimpleNamespace(type='private'), answer=AsyncMock())
    await on_autodelete_interval(msg, session, owner, settings, state)
    assert await settings_service.get_raw(session, cleanup.SETTING) == '120'
    assert await settings_service.payments_enabled(session)
    service.configure.assert_awaited_once_with(120)
    assert 'Старые сообщения не затронуты' in msg.answer.await_args.args[0]


async def test_transient_failure_is_retried_and_not_treated_as_success(db):
    service = cleanup.MessageCleanup()
    now = datetime.utcnow()
    async with create_session() as s:
        s.add(PendingBotMessageDeletion(chat_id=321, message_id=17,
              sent_at=now, delete_after=now - timedelta(seconds=1)))
        await s.commit()
    bot = SimpleNamespace(delete_message=AsyncMock(side_effect=TimeoutError()))
    await service._delete_due(bot)
    async with create_session() as s:
        row = (await s.execute(select(PendingBotMessageDeletion))).scalar_one()
        assert row.message_id == 17 and row.delete_after > datetime.utcnow()


async def test_middleware_is_pass_through_if_send_fails(db):
    service = cleanup.MessageCleanup()
    service.interval = 5
    request = AsyncMock(side_effect=RuntimeError('send failed'))
    with pytest.raises(RuntimeError):
        await service.middleware(request, None, SimpleNamespace(__api_method__='sendMessage'))
    assert service.queue.empty()


async def test_start_restores_saved_interval_and_existing_due_jobs(db):
    from app.services.settings_service import set_value
    async with create_session() as s:
        await set_value(s, cleanup.SETTING, 2)
        s.add(PendingBotMessageDeletion(chat_id=123, message_id=18,
              sent_at=datetime.utcnow(), delete_after=datetime.utcnow() - timedelta(seconds=1)))
        await s.commit()
    bot = SimpleNamespace(delete_message=AsyncMock())
    service = cleanup.MessageCleanup()
    await service.start(bot)
    await service._delete_due(bot)
    await service.stop()
    assert service.interval == 2
    assert bot.delete_message.await_count >= 1


async def test_default_is_fifteen_minutes_and_saved_off_is_respected(db):
    from app.services.settings_service import set_value
    service = cleanup.MessageCleanup()
    await service.start(SimpleNamespace())
    assert service.interval == 900
    await service.stop()
    async with create_session() as session:
        await set_value(session, cleanup.SETTING, 0)
        await session.commit()
    await service.start(SimpleNamespace())
    assert service.interval == 0
    await service.stop()


async def test_ai_answer_preserved_only_in_private_even_with_cleanup_enabled(db):
    service = cleanup.MessageCleanup()
    service.interval = 900
    private = telegram_message(54321, 'private', 1)
    group = telegram_message(-54321, 'supergroup', 2)
    with cleanup.preserve_ai_response():
        await service.middleware(AsyncMock(return_value=private), None, SimpleNamespace(__api_method__='sendMessage'))
        await service.middleware(AsyncMock(return_value=group), None, SimpleNamespace(__api_method__='sendMessage'))
    await service._persist_queue()
    async with create_session() as session:
        rows = (await session.execute(select(PendingBotMessageDeletion))).scalars().all()
        assert [(row.chat_id, row.message_id) for row in rows] == [(-54321, 2)]
