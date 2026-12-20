"""Навигация по моделям без реальных запросов к провайдерам."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import select

from app.ai.model_groups import catalog_groups, load_catalog_groups, groups_for_model
from app.ai.polza_catalog import sync_catalog
from app.database.models import AIModel, Provider
from app.keyboards.user import models_list_kb
from app.states import ModelSearchStates
from tests.test_polza_catalog import record


def test_catalog_grouping_uses_only_explicit_metadata():
    raw = record()
    raw['task_tags'] = ['код', 'чат']
    raw['architecture']['input_modalities'].append('image')
    assert catalog_groups(raw) == ['chat', 'code', 'image']
    raw.pop('task_tags')
    raw['architecture']['input_modalities'] = ['text']
    raw['name'] = 'В названии code и vision — это не подтверждение'
    assert catalog_groups(raw) == ['chat']


@pytest.mark.asyncio
async def test_sync_saves_group_metadata_without_enabling_vision(session):
    provider = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    slug = 'example/code-test'
    raw = record(slug)
    raw['task_tags'] = ['код']
    raw['architecture']['input_modalities'].append('image')
    added, _, _ = await sync_catalog(session, provider, {slug: raw}, 42)
    assert added == [slug]
    model = (await session.execute(select(AIModel).where(AIModel.slug == slug))).scalar_one()
    assert model.capabilities == 'text'  # фильтр не включает фото или AUTO по коду
    assert groups_for_model(model, await load_catalog_groups(session)) == {'chat', 'code', 'image'}


def test_navigation_callbacks_carry_group_and_fit_telegram():
    kb = models_list_kb([(13, 'Название', True, True, False)], 1, 4, 'output', 'code', True)
    callbacks = [button.callback_data for row in kb.inline_keyboard for button in row]
    assert 'c:models:2:output:code' in callbacks
    assert 'c:model_search:output:code' in callbacks
    assert 'c:model_reset:output:code' in callbacks
    assert all(len(value.encode('utf-8')) <= 64 for value in callbacks)


@pytest.mark.asyncio
async def test_search_is_user_scoped_and_retains_group(monkeypatch):
    from app.handlers import chat
    storage = MemoryStorage()
    state1 = FSMContext(storage, StorageKey(bot_id=1, chat_id=10, user_id=10))
    state2 = FSMContext(storage, StorageKey(bot_id=1, chat_id=11, user_id=11))
    callback = SimpleNamespace(data='c:model_search:input:code',
                               message=SimpleNamespace(chat=SimpleNamespace(type='private'), answer=AsyncMock()),
                               answer=AsyncMock())
    await chat.cb_model_search(callback, state1)
    assert await state1.get_state() == ModelSearchStates.waiting.state
    assert await state2.get_state() is None
    monkeypatch.setattr(chat, '_show_models', AsyncMock())
    message = SimpleNamespace(text='deepseek', answer=AsyncMock())
    await chat.on_model_search(message, state1, None, None, None)
    assert await state1.get_state() is None
    assert (await state1.get_data())['model_search_query'] == 'deepseek'
    assert (await state2.get_data()).get('model_search_query') is None
    assert chat._show_models.await_args.args[5:] == ('input', 'code', 'deepseek')
    await storage.close()


@pytest.mark.asyncio
async def test_filter_search_and_popularity_before_unavailable(monkeypatch):
    from app.handlers import chat
    from app.services import limits
    from app.ai import model_groups
    provider = SimpleNamespace(name='other', base_url='https://example.test')
    def model(mid, name, count, status='ok'):
        return SimpleNamespace(id=mid, display_name=name, slug='vendor/' + name, status=status,
                               last_used_at=None, last_error=None, price_in=Decimal('1'), price_out=Decimal('2'),
                               category='text', capabilities='text', requests_total=count)
    entries = [(model(1, 'code_alpha', 2), provider, True, True),
               (model(2, 'code_beta', 10), provider, True, True),
               (model(3, 'code_failed', 100, 'down'), provider, False, True),
               (model(4, 'ordinary', 999), provider, True, True)]
    monkeypatch.setattr(chat.ai_router, 'list_for_user', AsyncMock(return_value=entries))
    monkeypatch.setattr(limits, 'effective_plan', lambda *args: SimpleNamespace(value='premium'))
    monkeypatch.setattr('app.ai.pricing.model_credit_rate', AsyncMock(return_value=Decimal('1')))
    monkeypatch.setattr(model_groups, 'load_catalog_groups', AsyncMock(return_value={1: {'code'}, 2: {'code'}, 3: {'code'}}))
    monkeypatch.setattr('app.ai.polza_catalog.load_popularity', AsyncMock(return_value=({'vendor/code_beta': 0, 'vendor/code_alpha': 1, 'vendor/code_failed': 2}, '2026-12-19T12:00:00+00:00')))
    seen = []
    monkeypatch.setattr(chat, 'models_list_kb', lambda rows, *args: seen.extend(rows))
    event = SimpleNamespace(answer=AsyncMock())
    await chat._show_models(event, None, None, SimpleNamespace(), 0, 'default', 'code', 'code_')
    assert [row[0] for row in seen] == [2, 1, 3]
    assert 'популярность по Polza' in event.answer.await_args.args[0]


def test_code_name_is_a_display_hint_only():
    model = SimpleNamespace(id=1, category='text', capabilities='text', slug='vendor/example-coder', display_name='Example Coder')
    assert groups_for_model(model, {}) == {'chat', 'code'}
    assert model.capabilities == 'text'


@pytest.mark.asyncio
async def test_search_refuses_to_interrupt_other_forms():
    from app.handlers import chat
    storage = MemoryStorage()
    state = FSMContext(storage, StorageKey(bot_id=1, chat_id=12, user_id=12))
    await state.set_state('other:form')
    callback = SimpleNamespace(data='c:model_search:default:all',
                               message=SimpleNamespace(chat=SimpleNamespace(type='private'), answer=AsyncMock()),
                               answer=AsyncMock())
    await chat.cb_model_search(callback, state)
    assert await state.get_state() == 'other:form'
    callback.answer.assert_awaited_once()
    assert callback.answer.await_args.kwargs['show_alert'] is True
    await storage.close()


@pytest.mark.asyncio
async def test_leaving_search_does_not_interrupt_other_forms(monkeypatch):
    from app.handlers import chat
    storage = MemoryStorage()
    state = FSMContext(storage, StorageKey(bot_id=1, chat_id=13, user_id=13))
    await state.set_state(ModelSearchStates.waiting)
    monkeypatch.setattr(chat, '_show_chat', AsyncMock())
    await chat.cb_chat(SimpleNamespace(), None, None, None, state)
    assert await state.get_state() is None
    await state.set_state('other:form')
    await chat.cb_chat(SimpleNamespace(), None, None, None, state)
    assert await state.get_state() == 'other:form'
    await storage.close()
