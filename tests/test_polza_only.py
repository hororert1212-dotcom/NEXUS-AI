"""Переход на одного провайдера без удаления истории и повторных расходов."""
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.ai import polza_catalog, router
from app.database.models import Provider
from app.services import polza_only
from app.services.settings_service import get_raw


async def test_policy_preserves_records_and_hides_other_models(session, settings):
    providers = list((await session.execute(select(Provider))).scalars())
    assert any(p.enabled and p.name != 'polza' for p in providers)
    original_ids = {p.name: p.id for p in providers}
    assert await polza_only.apply(session, settings)
    assert all(p.enabled == (p.name == 'polza') for p in providers)
    assert {p.name: p.id for p in providers} == original_ids
    assert 'openai' in await get_raw(session, 'provider_policy_previous_enabled_v1')
    rows = await router.list_for_user(session, 'owner', settings)
    assert all(provider.name == 'polza' for _, provider, _, _ in rows)
    # Повторный запуск не меняет настройки владельца и не перезаписывает снимок.
    previous = await get_raw(session, 'provider_policy_previous_enabled_v1')
    assert not await polza_only.apply(session, settings)
    assert previous == await get_raw(session, 'provider_policy_previous_enabled_v1')


async def test_catalog_refresh_retries_and_marks_only_success(session, settings, monkeypatch):
    await polza_only.apply(session, settings)
    monkeypatch.setattr(polza_only.registry, 'resolve_key', lambda *args: 'test-key')
    fetch = AsyncMock(side_effect=polza_catalog.CatalogError('ошибка'))
    monkeypatch.setattr(polza_catalog, 'fetch_catalog', fetch)
    sync = AsyncMock(return_value=([], [], {}))
    monkeypatch.setattr(polza_catalog, 'sync_catalog', sync)
    with pytest.raises(polza_catalog.CatalogError):
        await polza_only.refresh_catalog(session, settings)
    assert await get_raw(session, polza_only.CATALOG_KEY) is None
    fetch.side_effect = None
    fetch.return_value = {}
    await polza_only.refresh_catalog(session, settings)
    assert await get_raw(session, polza_only.CATALOG_KEY) == 'true'
    await polza_only.refresh_catalog(session, settings)
    assert fetch.await_count == 2 and sync.await_count == 1


async def test_reapplies_disabled_legacy_without_changing_polza_or_snapshot(session, settings):
    await polza_only.apply(session, settings)
    old = (await session.execute(select(Provider).where(Provider.name == 'openai'))).scalar_one()
    polza = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    snapshot = await get_raw(session, 'provider_policy_previous_enabled_v1')
    old.enabled = True
    polza.enabled = False
    await session.commit()
    assert not await polza_only.apply(session, settings)
    assert not old.enabled and not polza.enabled
    assert snapshot == await get_raw(session, 'provider_policy_previous_enabled_v1')


async def test_old_callbacks_cannot_open_legacy_records(session, user_factory, settings):
    from types import SimpleNamespace
    from app.database.models import AIModel
    from app.admin import providers as admin
    await polza_only.apply(session, settings)
    owner = await user_factory(user_id=settings.owner_id)
    legacy = (await session.execute(select(Provider).where(Provider.name == 'openai'))).scalar_one()
    model = (await session.execute(select(AIModel).where(AIModel.provider_id == legacy.id).limit(1))).scalar_one()
    cb = SimpleNamespace(data=f'a:api:{legacy.id}:test', answer=AsyncMock())
    await admin.cb_api(cb, session, owner, settings, SimpleNamespace())
    assert 'скрыто' in cb.answer.await_args.args[0]
    cb = SimpleNamespace(data=f'a:m:{model.id}:del_yes', answer=AsyncMock())
    await admin.cb_model_actions(cb, session, owner, settings, SimpleNamespace())
    assert 'скрыта' in cb.answer.await_args.args[0]
    assert await session.get(AIModel, model.id) is not None


async def test_user_catalog_hides_unavailable_but_diagnostic_keeps_records(session, settings):
    from app.ai.polza_catalog import sync_catalog
    from tests.test_polza_catalog import record
    await polza_only.apply(session, settings)
    polza = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    polza.api_key = 'test-key'
    polza.api_key_env = None
    await sync_catalog(session, polza, {'example/working': record('example/working'), 'example/down': record('example/down')}, 42)
    from app.database.models import AIModel
    down = (await session.execute(select(AIModel).where(AIModel.slug == 'example/down'))).scalar_one()
    down.status = 'down'
    await session.flush()
    visible = await router.list_for_user(session, 'owner', settings)
    assert [row[0].slug for row in visible] == ['example/working']
    diagnostic = await router.list_for_user(session, 'owner', settings, include_unavailable=True)
    assert {row[0].slug for row in diagnostic} >= {'example/working', 'example/down'}
    assert await session.get(AIModel, down.id) is not None


async def test_group_selection_hides_unpriced_models_and_disabled_legacy(session, settings):
    from app.ai.polza_catalog import sync_catalog
    from app.handlers.groups import _model_choices
    from tests.test_polza_catalog import record
    await polza_only.apply(session, settings)
    polza = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    polza.api_key, polza.api_key_env = 'fake', None
    await sync_catalog(session, polza, {'example/good': record('example/good'), 'example/bad': record('example/bad')}, 42)
    from app.database.models import AIModel
    bad = (await session.execute(select(AIModel).where(AIModel.slug == 'example/bad'))).scalar_one()
    await sync_catalog(session, polza, {'example/bad': record('example/bad', overrides=[{'price': '9'}])}, 42)
    choices = await _model_choices(session, settings)
    assert {model.slug for model, _ in choices} == {'example/good'}
    assert await session.get(AIModel, bad.id) is not None


async def test_quota_panel_hides_old_providers_and_rejects_old_id(session, user_factory, settings, monkeypatch):
    from types import SimpleNamespace
    from app.admin import requests as admin
    await polza_only.apply(session, settings)
    owner = await user_factory(user_id=settings.owner_id)
    old = (await session.execute(select(Provider).where(Provider.name == 'openai'))).scalar_one()
    render = AsyncMock()
    monkeypatch.setattr(admin, 'admin_edit', render)
    state = SimpleNamespace(set_state=AsyncMock(), clear=AsyncMock())
    await admin.quotas(SimpleNamespace(), session, owner, settings, state)
    text = render.await_args.args[1]
    assert 'polza' in text and 'openai' not in text
    message = SimpleNamespace(text=f'api {old.id} 5', answer=AsyncMock())
    await admin.set_quota(message, session, owner, settings, state)
    assert 'скрыто' in message.answer.await_args.args[0]
    assert await get_raw(session, f'request_limit:api:{old.id}') is None
