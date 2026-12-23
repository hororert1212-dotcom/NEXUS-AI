"""Настройки каждого чата и удаление только известных сообщений бота."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.types import Chat, Message
from sqlalchemy import select

from app.database.models import PendingBotMessageDeletion, TrackedBotMessage, AIModel
from app.database.session import create_session
from app.services import message_cleanup, message_controls, settings_service


def sent(chat_id, mid):
    return Message(message_id=mid, date=datetime.now(timezone.utc), chat=Chat(id=chat_id, type='private' if chat_id > 0 else 'group'), text='секрет')


async def test_chats_have_independent_intervals_and_tracking_even_when_off(db):
    service = message_cleanup.MessageCleanup()
    await service.configure_chat(10, 2)
    await service.configure_chat(-10, 10)
    await service.configure_chat(-11, 0)
    for chat in [10, -10, -11]:
        await service.middleware(AsyncMock(return_value=sent(chat, 1)), None, SimpleNamespace(__api_method__='sendMessage'))
    await service._persist_queue()
    async with create_session() as s:
        tracks = (await s.execute(select(TrackedBotMessage))).scalars().all()
        pending = (await s.execute(select(PendingBotMessageDeletion))).scalars().all()
        assert len(tracks) == 3
        assert {x.chat_id: (x.delete_after - x.sent_at).total_seconds() for x in pending} == {10: 2, -10: 10}
    await service.configure_chat(-10, 0)
    async with create_session() as s:
        pending = (await s.execute(select(PendingBotMessageDeletion))).scalars().all()
        assert [x.chat_id for x in pending] == [10]
        assert len((await s.execute(select(TrackedBotMessage))).scalars().all()) == 3


async def test_bulk_only_known_ids_from_requested_chat_and_one_time(db, monkeypatch):
    service = message_cleanup.MessageCleanup()
    monkeypatch.setattr(message_controls, 'manager', service)
    now = datetime.utcnow()
    async with create_session() as s:
        s.add_all([TrackedBotMessage(chat_id=-10, message_id=1, sent_at=now),
                   TrackedBotMessage(chat_id=-10, message_id=2, sent_at=now),
                   TrackedBotMessage(chat_id=-11, message_id=3, sent_at=now),
                   TrackedBotMessage(chat_id=-10, message_id=4, sent_at=now-timedelta(hours=49))])
        await s.commit()
    msg = SimpleNamespace(chat=SimpleNamespace(id=-10), answer=AsyncMock(), edit_text=AsyncMock())
    await message_controls.prepare(msg, 42)
    args = msg.answer.await_args
    assert 'Найдено 2' in args.args[0]
    data = args.kwargs['reply_markup'].inline_keyboard[0][0].callback_data
    bot = SimpleNamespace(delete_message=AsyncMock(return_value=True))
    cb = SimpleNamespace(data=data, message=msg, bot=bot, answer=AsyncMock())
    await message_controls.confirm(cb, 99)
    bot.delete_message.assert_not_awaited()
    await message_controls.confirm(cb, 42)
    assert [c.args for c in bot.delete_message.await_args_list] == [(-10, 1), (-10, 2)]
    assert 'Удалено: 2' in msg.edit_text.await_args.args[0]
    await message_controls.confirm(cb, 42)
    assert bot.delete_message.await_count == 2
    async with create_session() as s:
        assert {x.chat_id for x in (await s.execute(select(TrackedBotMessage))).scalars()} == {-10, -11}


async def test_personal_default_affects_new_personal_dialog_only(session, user_factory, settings):
    from app.database.repositories.dialogs import create_dialog
    from app.handlers.groups import _get_group_dialog
    user = await user_factory(user_id=77118, credits='1000')
    models = (await session.execute(select(AIModel).where(AIModel.enabled.is_(True)))).scalars().all()
    selected = models[-1]
    await settings_service.set_value(session, f'personal_default_model:{user.telegram_id}', 'slug:' + selected.slug)
    personal = await create_dialog(session, user.telegram_id)
    group = await _get_group_dialog(session, -9012, user.telegram_id)
    assert personal.model_slug == selected.slug
    assert group.id != personal.id and group.model_slug != selected.slug
    await settings_service.set_value(session, f'personal_default_model:{user.telegram_id}', 'auto')
    assert (await create_dialog(session, user.telegram_id)).model_slug is None


async def test_group_autodelete_requires_admin_and_scopes_chat(session, user_factory, settings, monkeypatch):
    from app.handlers import groups
    user = await user_factory(user_id=77119)
    config = SimpleNamespace(configure_chat=AsyncMock())
    monkeypatch.setattr(message_cleanup, 'manager', config)
    bot = SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(id=999, username='TestBot')), get_chat_member=AsyncMock(return_value=SimpleNamespace(status='member')))
    msg = SimpleNamespace(chat=SimpleNamespace(id=-9011), from_user=SimpleNamespace(id=user.telegram_id, is_bot=False), sender_chat=None,
                          text='/autodelete 5 мин', bot=bot, reply_to_message=None, answer=AsyncMock())
    await groups.group_message(msg, session, user, settings)
    config.configure_chat.assert_not_awaited()
    bot.get_chat_member.return_value.status = 'administrator'
    await groups.group_message(msg, session, user, settings)
    config.configure_chat.assert_awaited_once_with(-9011, 300)
    assert await settings_service.get_raw(session, message_cleanup.CHAT_SETTING + '-9011') == '300'


async def test_default_selector_saves_separately_and_rejects_group(session, user_factory, settings):
    from app.handlers.settings import default_pick
    from app.ai import registry
    user = await user_factory(user_id=settings.owner_id, credits='1000')
    rows = (await session.execute(select(AIModel))).scalars().all()
    chosen = next(m for m in rows if m.enabled)
    msg = SimpleNamespace(chat=SimpleNamespace(type='group', id=-100), answer=AsyncMock(), edit_text=AsyncMock())
    cb = SimpleNamespace(data=f'u:default_pick:{chosen.id}', message=msg, answer=AsyncMock())
    await default_pick(cb, session, user, settings)
    assert await settings_service.get_raw(session, f'personal_default_model:{user.telegram_id}') is None
    # AUTO доступен без сетевого вызова и относится только к личному чату.
    msg.chat.type, msg.chat.id = 'private', user.telegram_id
    cb.data = 'u:default_pick:0'
    await default_pick(cb, session, user, settings)
    assert await settings_service.get_raw(session, f'personal_default_model:{user.telegram_id}') == 'auto'


async def test_explicit_preferred_model_never_falls_back(session, user_factory, settings, fake_provider, monkeypatch):
    from app.ai import router
    from app.services import chat_service
    user = await user_factory(user_id=77130, credits='1000')
    model = (await session.execute(select(AIModel).where(AIModel.enabled.is_(True)).limit(1))).scalar_one()
    provider = await session.get(__import__('app.database.models', fromlist=['Provider']).Provider, model.provider_id)
    monkeypatch.setattr(router, 'pick_model', AsyncMock(return_value=(model, provider, 'auto')))
    outcome = await chat_service.handle_text(session, user, settings, 'привет', preferred_slug='missing/unavailable', require_preferred=True)
    assert not outcome.ok and outcome.error_kind == 'no_model'
    assert not fake_provider.calls


async def test_interval_persisted_and_restored_per_chat(db):
    async with create_session() as s:
        await settings_service.set_value(s, message_cleanup.SETTING, 50)
        await settings_service.set_value(s, message_cleanup.CHAT_SETTING + '-1', 0)
        await settings_service.set_value(s, message_cleanup.CHAT_SETTING + '-2', 180)
        await s.commit()
    service = message_cleanup.MessageCleanup()
    bot = SimpleNamespace(delete_message=AsyncMock())
    await service.start(bot)
    assert service.interval == 50
    assert service.chat_intervals[-1] == 0 and service.chat_intervals[-2] == 180
    await service.stop()


async def test_select_specific_default_private_model(session, user_factory, settings):
    from app.handlers.settings import default_pick
    from app.database.models import Provider
    from app.ai import registry
    user = await user_factory(user_id=settings.owner_id)
    rows = (await session.execute(select(AIModel, Provider).join(Provider, AIModel.provider_id == Provider.id))).all()
    model = next(m for m, p in rows if registry.model_usable(m, p, settings))
    msg = SimpleNamespace(chat=SimpleNamespace(type='private', id=user.telegram_id), answer=AsyncMock(), edit_text=AsyncMock())
    cb = SimpleNamespace(data=f'u:default_pick:{model.id}', message=msg, answer=AsyncMock())
    await default_pick(cb, session, user, settings)
    assert await settings_service.get_raw(session, f'personal_default_model:{user.telegram_id}') == 'slug:' + model.slug
    assert 'текущий диалог и группы не изменены' in msg.edit_text.await_args.args[0]
