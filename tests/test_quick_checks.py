"""Выборочные проверки: без сети и платных запросов."""
import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.admin import quick_checks as qc
from app.keyboards.admin import dashboard_kb
from app.services.chat_service import ChatOutcome


def callback(data):
    return SimpleNamespace(data=data, answer=AsyncMock(),
                           message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()))


def test_dashboard_has_quick_checks():
    assert any(button.callback_data == 'qc:menu' for row in dashboard_kb().inline_keyboard for button in row)


async def test_sections_are_separate_and_make_no_model_call(session, user_factory, settings, monkeypatch):
    user = await user_factory(user_id=settings.owner_id)
    call = AsyncMock()
    monkeypatch.setattr(qc.chat_service, 'handle_text', call)
    for name in qc.SECTION_TEXT:
        cb = callback('qc:section:' + name)
        await qc.section(cb, user, settings)
        text = cb.message.edit_text.await_args.args[0]
        assert ('не подключ' in text or 'экспериментальная' in text) and 'не проверка генерации' in text
    call.assert_not_awaited()


async def test_permission_denied_before_any_request(session, user_factory, settings, monkeypatch):
    user = await user_factory(user_id=81234)
    available = AsyncMock()
    monkeypatch.setattr(qc, 'available_models', available)
    cb = callback('qc:models:0')
    await qc.models(cb, session, user, settings)
    available.assert_not_awaited()
    assert cb.answer.await_args.kwargs['show_alert']


async def test_model_requires_confirmation_and_runs_only_once(session, user_factory, settings, monkeypatch):
    user = await user_factory(user_id=settings.owner_id)
    model = SimpleNamespace(id=123, slug='test/model', display_name='Test <name>')
    monkeypatch.setattr(qc, 'available_models', AsyncMock(return_value=[model]))
    call = AsyncMock(return_value=ChatOutcome(ok=True, credits_spent=Decimal('1')))
    monkeypatch.setattr(qc.chat_service, 'handle_text', call)
    select_cb = callback('qc:model:123')
    await qc.model_confirm(select_cb, session, user, settings)
    assert 'платным' in select_cb.message.edit_text.await_args.args[0]
    assert 'Test &lt;name&gt;' in select_cb.message.edit_text.await_args.args[0]
    call.assert_not_awaited()
    token = qc._confirmations[user.telegram_id][0]
    run_cb = callback('qc:run:' + token)
    await qc.model_run(run_cb, session, user, settings)
    await qc.model_run(run_cb, session, user, settings)
    call.assert_awaited_once()
    args, kwargs = call.await_args
    assert kwargs['preferred_slug'] == 'test/model' and kwargs['require_preferred']
    assert kwargs['max_tokens'] == 8 and len(kwargs['stateless_messages']) == 1
    assert 'Получен ответ' in run_cb.message.answer.await_args.args[0]
    assert 'уже использовано' in run_cb.answer.await_args.args[0]


async def test_concurrent_clicks_do_not_duplicate(session, user_factory, settings, monkeypatch):
    user = await user_factory(user_id=settings.owner_id)
    model = SimpleNamespace(id=124, slug='test/another', display_name='Test')
    monkeypatch.setattr(qc, 'available_models', AsyncMock(return_value=[model]))
    entered, release = asyncio.Event(), asyncio.Event()
    async def request(*args, **kwargs):
        entered.set()
        await release.wait()
        return ChatOutcome(ok=True)
    call = AsyncMock(side_effect=request)
    monkeypatch.setattr(qc.chat_service, 'handle_text', call)
    await qc.model_confirm(callback('qc:model:124'), session, user, settings)
    token = qc._confirmations[user.telegram_id][0]
    first = asyncio.create_task(qc.model_run(callback('qc:run:' + token), session, user, settings))
    await entered.wait()
    second = callback('qc:run:' + token)
    await qc.model_run(second, session, user, settings)
    release.set()
    await first
    call.assert_awaited_once()
    assert 'уже использовано' in second.answer.await_args.args[0]


async def test_expired_or_wrong_user_confirmation_cannot_run(session, user_factory, settings, monkeypatch):
    user = await user_factory(user_id=settings.owner_id)
    call = AsyncMock()
    monkeypatch.setattr(qc.chat_service, 'handle_text', call)
    qc._confirmations[user.telegram_id] = ('abc', 0, 1)
    cb = callback('qc:run:abc')
    await qc.model_run(cb, session, user, settings)
    call.assert_not_awaited()
    assert 'устарело' in cb.answer.await_args.args[0]
