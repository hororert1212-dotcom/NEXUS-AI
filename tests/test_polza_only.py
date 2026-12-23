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
