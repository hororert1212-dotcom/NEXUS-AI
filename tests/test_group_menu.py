"""Меню группы: защита архива и приглашений без Telegram-сети."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.database.models import GroupArchiveEntry
from app.handlers import groups


def make_callback(chat_id, user_id, data):
    return SimpleNamespace(data=data, message=SimpleNamespace(chat=SimpleNamespace(id=chat_id),
        text='📚 Архив группы', edit_text=AsyncMock(), answer=AsyncMock()), answer=AsyncMock(),
        from_user=SimpleNamespace(id=user_id))


async def test_full_history_entry_enforces_group_and_expiration(session, user_factory):
    user = await user_factory(user_id=99200)
    now = datetime.utcnow()
    row = GroupArchiveEntry(chat_id=-101, user_id=user.telegram_id, question='Вопрос', answer='Ответ ' + 'я' * 4000,
                            created_at=now, expires_at=now + timedelta(days=1))
    foreign = GroupArchiveEntry(chat_id=-102, user_id=user.telegram_id, question='Чужая группа', answer='Нет',
                                created_at=now, expires_at=now + timedelta(days=1))
    expired = GroupArchiveEntry(chat_id=-101, user_id=user.telegram_id, question='Старая', answer='Нет',
                                created_at=now - timedelta(days=3), expires_at=now - timedelta(days=1))
    session.add_all([row, foreign, expired])
    await session.flush()
    token = groups._new_history_menu(-101, user.telegram_id)
    callback = make_callback(-101, user.telegram_id, f'g:entry:{token}:{row.id}:0:0')
    await groups.group_menu_history_entry(callback, session, user)
    assert 'Запись · 1/' in callback.message.edit_text.await_args.args[0]
    markup = callback.message.edit_text.await_args.kwargs['reply_markup']
    assert any(b.callback_data.endswith(':1:0') for r in markup.inline_keyboard for b in r if b.callback_data.startswith('g:entry:'))
    for entry_id in (foreign.id, expired.id, 9223372036854775808):
        callback.data = f'g:entry:{token}:{entry_id}:0:0'
        await groups.group_menu_history_entry(callback, session, user)
        assert callback.answer.await_args.kwargs['show_alert']
    groups._group_history_menus.pop(token, None)
