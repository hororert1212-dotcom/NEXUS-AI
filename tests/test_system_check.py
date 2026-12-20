"""Диагностика без реальных вызовов Telegram и провайдеров."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.database.models import AIModel, Provider
from app.services import system_check
from tests.test_polza_catalog import record


def test_dashboard_has_separate_check_button():
    from app.keyboards.admin import dashboard_kb
    buttons = [button for row in dashboard_kb().inline_keyboard for button in row]
    assert any(button.callback_data == 'a:system_check' and 'реестры' in button.text for button in buttons)


@pytest.mark.asyncio
async def test_system_check_updates_polza_without_paid_calls_or_payment_changes(session, settings, monkeypatch):
    from app.services.settings_service import set_value, get_raw
    providers = list((await session.execute(select(Provider))).scalars())
    polza = next(p for p in providers if p.name == 'polza')
    polza.enabled = True
    polza.api_key = 'fake-secret-not-to-show'
    polza.api_key_env = None
    disabled = next(p for p in providers if p.name == 'ollama')
    old_disabled = (disabled.enabled, disabled.status, disabled.last_check_at)
    await set_value(session, 'payments_enabled', 'true')
    await session.commit()
    slug = 'example/system-check'
    fake_health = AsyncMock(return_value=SimpleNamespace(ok=True, error='fake-secret-not-to-show'))
    adapter = SimpleNamespace(healthcheck=fake_health, chat=AsyncMock())
    monkeypatch.setattr(system_check.registry, 'get_adapter', lambda *args: adapter)
    monkeypatch.setattr(system_check, 'fetch_catalog', AsyncMock(return_value={slug: record(slug)}))
    monkeypatch.setattr(system_check, 'fetch_popularity', AsyncMock(return_value=[slug]))
    bot = SimpleNamespace(get_me=AsyncMock())
    report = await system_check.run_check(session, settings, bot, 42)
    assert 'База данных: запрос выполнен' in report
    assert 'Telegram API: отвечает' in report
    assert 'Платежи: включены' in report
    assert 'Каталог Polza: добавлено 1' in report
    assert 'Рейтинг популярности Polza обновлён' in report
    assert 'платные запросы не отправлялись' in report
    assert 'fake-secret-not-to-show' not in report
    assert await get_raw(session, 'payments_enabled') == 'true'
    assert (disabled.enabled, disabled.status, disabled.last_check_at) == old_disabled
    assert (await session.execute(select(AIModel).where(AIModel.slug == slug))).scalar_one().provider_id == polza.id
    assert fake_health.await_count >= 1
    adapter.chat.assert_not_awaited()


@pytest.mark.asyncio
async def test_partial_errors_are_reported_and_old_popularity_kept(session, settings, monkeypatch):
    from app.ai.polza_catalog import CatalogError, load_popularity, save_popularity
    polza = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    polza.enabled = True
    polza.api_key, polza.api_key_env = 'fake-key', None
    await save_popularity(session, ['old/model'], 42)
    await session.commit()
    previous = await load_popularity(session)
    monkeypatch.setattr(system_check.registry, 'get_adapter', lambda *args: SimpleNamespace(healthcheck=AsyncMock(side_effect=RuntimeError('secret'))))
    monkeypatch.setattr(system_check, 'fetch_catalog', AsyncMock(return_value={}))
    monkeypatch.setattr(system_check, 'fetch_popularity', AsyncMock(side_effect=CatalogError()))
    bot = SimpleNamespace(get_me=AsyncMock(side_effect=RuntimeError('secret')))
    report = await system_check.run_check(session, settings, bot, 42)
    assert '❌ Telegram API' in report
    assert 'ошибка или таймаут' in report
    assert 'Рейтинг популярности не обновлён' in report
    assert await load_popularity(session) == previous
    assert 'secret' not in report


@pytest.mark.asyncio
async def test_database_failure_stops_check_without_network():
    session = SimpleNamespace(execute=AsyncMock(side_effect=RuntimeError('secret')), rollback=AsyncMock())
    bot = SimpleNamespace(get_me=AsyncMock())
    result = await system_check.run_check(session, SimpleNamespace(), bot, 42)
    assert 'База данных недоступна' in result
    assert 'secret' not in result
    bot.get_me.assert_not_awaited()
    session.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_only_owner_can_run_action(session, user_factory, settings, monkeypatch):
    from app.admin import dashboard
    owner = await user_factory(user_id=settings.owner_id)
    admin = await user_factory(user_id=67890, role='admin')
    runner = AsyncMock(return_value='Отчёт')
    monkeypatch.setattr(system_check, 'run_check', runner)
    progress = SimpleNamespace(edit_text=AsyncMock())
    callback = SimpleNamespace(answer=AsyncMock(), message=SimpleNamespace(answer=AsyncMock(return_value=progress)), bot=SimpleNamespace())
    await dashboard.cb_system_check(callback, session, admin, settings)
    runner.assert_not_awaited()
    callback.message.answer.assert_not_awaited()
    await dashboard.cb_system_check(callback, session, owner, settings)
    runner.assert_awaited_once()
    progress.edit_text.assert_awaited_once_with('Отчёт', parse_mode='HTML')


@pytest.mark.asyncio
async def test_duplicate_check_does_not_start_second_run(session, user_factory, settings):
    from app.admin import dashboard
    owner = await user_factory(user_id=settings.owner_id)
    callback = SimpleNamespace(answer=AsyncMock(), message=SimpleNamespace(answer=AsyncMock()), bot=SimpleNamespace())
    async with dashboard._system_check_lock:
        await dashboard.cb_system_check(callback, session, owner, settings)
    callback.answer.assert_awaited_once_with('Проверка уже выполняется. Дождитесь результата.', show_alert=True)
    callback.message.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_polza_key_not_sent_to_non_polza_healthcheck_host(session, settings, monkeypatch):
    polza = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    for item in (await session.execute(select(Provider))).scalars():
        item.enabled = item.id == polza.id
    polza.api_key, polza.api_key_env = 'fake-key', None
    polza.base_url = 'https://attacker.invalid/api/v1'
    await session.commit()
    adapters = []
    monkeypatch.setattr(system_check.registry, 'get_adapter', lambda provider, settings: adapters.append(provider))
    monkeypatch.setattr(system_check, 'fetch_catalog', AsyncMock(side_effect=system_check.CatalogError()))
    report = await system_check.run_check(session, settings, SimpleNamespace(get_me=AsyncMock()), 42)
    assert adapters == []
    assert 'ошибка или таймаут' in report


@pytest.mark.asyncio
async def test_catalog_failure_rolls_back_partial_import(session, settings, monkeypatch):
    from app.services.settings_service import set_value, get_raw
    polza = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    polza.enabled, polza.api_key, polza.api_key_env = True, 'fake-key', None
    await session.commit()
    monkeypatch.setattr(system_check.registry, 'get_adapter', lambda *args: SimpleNamespace(healthcheck=AsyncMock(return_value=SimpleNamespace(ok=True))))
    monkeypatch.setattr(system_check, 'fetch_catalog', AsyncMock(return_value={}))
    monkeypatch.setattr(system_check, 'fetch_popularity', AsyncMock(return_value=['test/rank']))
    async def broken_sync(session, provider, catalog, actor):
        await set_value(session, 'test_partial_import', 'incomplete')
        raise RuntimeError('fake secret')
    monkeypatch.setattr(system_check, 'sync_catalog', broken_sync)
    report = await system_check.run_check(session, settings, SimpleNamespace(get_me=AsyncMock()), 42)
    assert 'Каталог Polza не сохранён' in report
    assert await get_raw(session, 'test_partial_import') is None
    assert 'fake secret' not in report
