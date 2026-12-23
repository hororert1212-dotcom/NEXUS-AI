"""Настройка передачи истории отдельно для личных и групповых диалогов."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers.chat import cb_personal_memory
from app.keyboards.user import chat_kb
from app.services import chat_service, personal_memory
from app.database.repositories import dialogs as dialogs_repo


async def test_personal_history_can_be_disabled_and_restored(session, user_factory, settings, fake_provider):
    user = await user_factory(user_id=81001, credits='10000')
    other = await user_factory(user_id=81002, credits='10000')
    assert await personal_memory.enabled(session, user.telegram_id)
    assert (await chat_service.handle_text(session, user, settings, 'первый запрос')).ok
    await personal_memory.set_enabled(session, user.telegram_id, False)
    await session.commit()
    assert (await chat_service.handle_text(session, user, settings, 'без контекста')).ok
    assert [m.role for m in fake_provider.calls[-1][1]] == ['system', 'user']
    assert fake_provider.calls[-1][1][-1].content == 'без контекста'
    dialog = await dialogs_repo.get_active_dialog(session, user.telegram_id)
    assert len(await dialogs_repo.get_history(session, dialog.id)) == 4
    assert await personal_memory.enabled(session, other.telegram_id)
    await personal_memory.set_enabled(session, user.telegram_id, True)
    await session.commit()
    assert (await chat_service.handle_text(session, user, settings, 'память снова')).ok
    texts = [m.content for m in fake_provider.calls[-1][1]]
    assert 'первый запрос' in texts and 'без контекста' in texts


async def test_personal_setting_does_not_change_group_dialog(session, user_factory, settings, fake_provider):
    from app.ai import history
    user = await user_factory(user_id=81003, credits='10000')
    dialog = await history.new_dialog(session, user)
    await history.append_exchange(session, dialog, 'групповая история', 'ответ')
    await personal_memory.set_enabled(session, user.telegram_id, False)
    await session.commit()
    result = await chat_service.handle_text(session, user, settings, 'в группе', kind='group_chat', dialog_override=dialog)
    assert result.ok
    assert 'групповая история' in [m.content for m in fake_provider.calls[-1][1]]


async def test_memory_callback_private_and_visible(session, user_factory):
    user = await user_factory(user_id=81004)
    buttons = [b.callback_data for row in chat_kb().inline_keyboard for b in row]
    assert 'c:memory' in buttons
    msg = SimpleNamespace(chat=SimpleNamespace(type='private'), answer=AsyncMock())
    cb = SimpleNamespace(data='c:memory:off', message=msg, answer=AsyncMock())
    await cb_personal_memory(cb, session, user)
    assert not await personal_memory.enabled(session, user.telegram_id)
    assert 'по-прежнему сохраняется' in msg.answer.await_args.args[0]
    cb.data = 'c:memory:on'
    await cb_personal_memory(cb, session, user)
    assert await personal_memory.enabled(session, user.telegram_id)
    cb.data = 'c:memory:off'
    msg.chat.type = 'group'
    await cb_personal_memory(cb, session, user)
    assert await personal_memory.enabled(session, user.telegram_id)
    assert cb.answer.await_args.kwargs['show_alert'] is True


async def test_memory_screen_localized_and_reuses_existing_message(session, user_factory):
    from app.services.settings_service import set_value
    user = await user_factory(user_id=81005)
    await set_value(session, f'interface_language:{user.telegram_id}', 'en')
    msg = SimpleNamespace(chat=SimpleNamespace(type='private'), answer=AsyncMock(), edit_text=AsyncMock())
    cb = SimpleNamespace(data='c:memory:off', message=msg, answer=AsyncMock())
    await cb_personal_memory(cb, session, user)
    assert 'conversation is still saved' in msg.edit_text.await_args.args[0]
    assert not await personal_memory.enabled(session, user.telegram_id)
    msg.answer.assert_not_awaited()
