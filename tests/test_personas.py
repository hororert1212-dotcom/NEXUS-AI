"""Характеры: изоляция, настоящий расчёт чата и серверная проверка прав."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import groups
from app.services import chat_service, personas


async def test_selection_is_isolated_and_rejects_unknown(session, user_factory):
    user = await user_factory(user_id=99001)
    assert await personas.get(session, 'private', user.telegram_id) == 'normal'
    assert await personas.get(session, 'group', -1001) == 'normal'
    await personas.choose(session, 'private', user.telegram_id, 'bold', user.telegram_id)
    await personas.choose(session, 'group', -1001, 'poet', user.telegram_id)
    await session.commit()
    assert await personas.get(session, 'private', user.telegram_id) == 'bold'
    assert await personas.get(session, 'private', user.telegram_id + 1) == 'normal'
    assert await personas.get(session, 'group', -1001) == 'poet'
    assert await personas.get(session, 'group', -1002) == 'normal'
    with pytest.raises(ValueError):
        await personas.choose(session, 'group', -1001, 'custom-prompt', user.telegram_id)
    assert await personas.get(session, 'group', -1001) == 'poet'


async def test_private_instruction_reaches_real_chat_pipeline_and_billing(session, user_factory, settings, fake_provider):
    from sqlalchemy import select
    from app.database.models import LimitPeriod, RequestStat
    user = await user_factory(user_id=99002, credits='1000')
    await personas.choose(session, 'private', user.telegram_id, 'bold', user.telegram_id)
    await session.commit()
    outcome = await chat_service.handle_text(session, user, settings, 'Привет')
    assert outcome.ok
    messages = fake_provider.calls[-1][1]
    assert any(m.role == 'system' and personas.instruction('bold') in m.content for m in messages)
    assert (await session.execute(select(LimitPeriod).where(LimitPeriod.user_id == user.telegram_id))).scalar_one().messages_used == 1
    assert (await session.execute(select(RequestStat).where(RequestStat.user_id == user.telegram_id))).scalar_one().kind == 'chat'
    # Групповой запрос должен получать только собственный стиль, а не личный.
    outcome = await chat_service.handle_text(session, user, settings, 'Вопрос', kind='group_chat', system_hint=personas.instruction('poet'))
    assert outcome.ok
    systems = [m.content for m in fake_provider.calls[-1][1] if m.role == 'system']
    assert personas.instruction('poet') in systems and personas.instruction('bold') not in systems


async def test_group_selection_checks_admin_at_click_time(session, user_factory, settings, monkeypatch):
    user = await user_factory(user_id=99003)
    message = SimpleNamespace(chat=SimpleNamespace(id=-1001), edit_text=AsyncMock(), answer=AsyncMock())
    callback = SimpleNamespace(bot=object(), message=message, data='g:persona:bold', answer=AsyncMock())
    monkeypatch.setattr(groups, '_is_admin', AsyncMock(return_value=False))
    await groups.group_persona_select(callback, session, user, settings)
    assert await personas.get(session, 'group', -1001) == 'normal'
    assert callback.answer.await_args.kwargs['show_alert']
    monkeypatch.setattr(groups, '_is_admin', AsyncMock(return_value=True))
    await groups.group_persona_select(callback, session, user, settings)
    assert await personas.get(session, 'group', -1001) == 'bold'
    assert await personas.get(session, 'group', -1002) == 'normal'
    assert message.edit_text.await_count == 1


async def test_private_menu_switch_clears_pending_image_input(session, user_factory):
    from app.handlers import personas as ui
    from app.handlers.image_generation import ImageInputStates
    user = await user_factory(user_id=99004)
    state = SimpleNamespace(get_state=AsyncMock(return_value=ImageInputStates.prompt.state), clear=AsyncMock())
    message = SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock())
    callback = SimpleNamespace(message=message, data='p:set:kind', answer=AsyncMock())
    await ui.select(callback, session, user, state)
    state.clear.assert_awaited_once()
    assert await personas.get(session, 'private', user.telegram_id) == 'kind'
