"""История ограничена группой, сроком и явной очисткой."""
from datetime import datetime, timedelta

from app.services import group_archive, group_memory
from app.database.models import GroupArchiveEntry


def test_retention_and_calendar_month_end():
    now = datetime(2026, 8, 31, 12)
    assert group_archive.expiration(now, 'free') == now + timedelta(hours=48)
    assert group_archive.expiration(now, 'trial') == now + timedelta(days=7)
    assert group_archive.expiration(now, 'premium') == now + timedelta(days=30)
    assert group_archive.expiration(now, 'pro') == datetime(2027, 2, 28, 12)
    assert group_archive.expiration(now, 'unknown') == now + timedelta(hours=48)


async def test_search_is_scoped_and_expired_is_hidden(session, user_factory):
    user = await user_factory(user_id=83631)
    now = datetime.utcnow()
    for chat, text, expires in [(-1, 'Кот 100%', now + timedelta(days=1)),
                                (-2, 'Кот', now + timedelta(days=1)),
                                (-1, 'старый', now - timedelta(seconds=1))]:
        session.add(GroupArchiveEntry(chat_id=chat, user_id=user.telegram_id, question=text,
                                      answer='ответ', created_at=now, expires_at=expires))
    await session.flush()
    assert len(await group_archive.search(session, -1)) == 1
    assert len(await group_archive.search(session, -2)) == 1
    assert not await group_archive.search(session, -1, '_')
    assert len(await group_archive.search(session, -1, '%')) == 1
    await group_archive.prune(session)
    await group_memory.clear_group_memory(session, -1, user.telegram_id)
    assert not await group_archive.search(session, -1)
    assert len(await group_archive.search(session, -2)) == 1


def test_subscription_retention_uses_active_purchased_plan_not_owner_role():
    from types import SimpleNamespace
    now = datetime(2026, 1, 1)
    user = SimpleNamespace(plan='pro', plan_expires_at=now + timedelta(days=1), role='owner')
    assert group_archive.subscription_plan(user, now) == 'pro'
    user.plan_expires_at = now
    assert group_archive.subscription_plan(user, now) == 'free'
    user.plan = 'owner'
    assert group_archive.subscription_plan(user, now) == 'free'


async def test_history_only_shows_current_group_and_plain_text(session, user_factory):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.handlers.groups import _show_group_history
    user = await user_factory(user_id=83632)
    await group_archive.save(session, -10, user.telegram_id, '<вопрос>', 'ответ', 'free')
    await group_archive.save(session, -11, user.telegram_id, 'чужая группа', 'секрет', 'free')
    message = SimpleNamespace(chat=SimpleNamespace(id=-10), answer=AsyncMock())
    await _show_group_history(message, session, '')
    sent = '\n'.join(c.args[0] for c in message.answer.await_args_list)
    assert '<вопрос>' in sent and 'секрет' not in sent
    assert all(c.kwargs.get('parse_mode') is None for c in message.answer.await_args_list)


async def test_archive_deleted_with_users_group_memory(session, user_factory):
    user = await user_factory(user_id=83633)
    await group_archive.save(session, -10, user.telegram_id, 'вопрос', 'ответ', 'free')
    await group_memory.clear_user_group_memory(session, user.telegram_id)
    assert not await group_archive.search(session, -10)


async def test_context_pruning_keeps_personal_dialog_and_uses_current_plan(session, user_factory):
    from app.database.models import Dialog, DialogMessage, GroupDialog, GroupDuelMemory
    now = datetime.utcnow()
    user = await user_factory(user_id=83634)
    personal = Dialog(user_id=user.telegram_id, title='Личный')
    group = Dialog(user_id=user.telegram_id, title='Группа')
    session.add_all([personal, group])
    await session.flush()
    session.add(GroupDialog(chat_id=-1, user_id=user.telegram_id, dialog_id=group.id))
    session.add_all([
        DialogMessage(dialog_id=personal.id, role='user', content='личное', created_at=now - timedelta(days=3)),
        DialogMessage(dialog_id=group.id, role='user', content='старое', created_at=now - timedelta(days=3)),
        DialogMessage(dialog_id=group.id, role='user', content='новое', created_at=now - timedelta(hours=1)),
        GroupDuelMemory(chat_id=-1, user_id=user.telegram_id, topic='тема', speaker='ии', content='старое', created_at=now - timedelta(days=3)),
    ])
    await session.flush()
    group_archive._context_cursors.update(dialog=0, duel=0)
    await group_archive.prune_context(session, now)
    from sqlalchemy import select
    messages = (await session.execute(select(DialogMessage.content))).scalars().all()
    assert sorted(messages) == ['личное', 'новое']
    assert not (await session.execute(select(GroupDuelMemory))).scalars().all()


async def test_group_history_translates_labels_not_archived_text(session, user_factory):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.handlers.groups import _show_group_history
    user = await user_factory(user_id=83635)
    await group_archive.save(session, -20, user.telegram_id, 'оригинальный вопрос', 'оригинальный ответ', 'free')
    message = SimpleNamespace(chat=SimpleNamespace(id=-20), answer=AsyncMock())
    await _show_group_history(message, session, '', 'en')
    combined = '\n'.join(item.args[0] for item in message.answer.await_args_list)
    assert 'Group history' in combined and 'Question: оригинальный вопрос' in combined
    assert 'Answer: оригинальный ответ' in combined
    message.answer.reset_mock()
    await _show_group_history(message, session, '', 'kk')
    combined = '\n'.join(item.args[0] for item in message.answer.await_args_list)
    assert 'Топ тарихы' in combined and 'Сұрақ: оригинальный вопрос' in combined
