"""Диагностика без платных запросов, подставных реальных моделей и аудиоданных."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.ai import polza_catalog
from app.database.models import AIModel, Provider
from app.services.audio_model_check import check, declares_audio_input


def item(inputs, outputs=('text',), kind='chat'):
    return {'type': kind, 'architecture': {'input_modalities': inputs, 'output_modalities': list(outputs)}}


def test_input_capability_requires_confirmed_audio_to_text():
    assert declares_audio_input(item(['text', 'audio']))
    assert not declares_audio_input(item(['text']))
    assert not declares_audio_input(item(['audio'], ('audio',)))
    assert not declares_audio_input(item(['audio'], kind='stt'))
    assert not declares_audio_input({'type': 'chat', 'architecture': {'input_modalities': 'audio', 'output_modalities': ['text']}})
    assert not declares_audio_input(None)


async def test_checks_only_registered_allowed_active_models(session, user_factory, settings, monkeypatch):
    provider = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    provider.enabled = True
    provider.api_key = 'fake-test-key'
    provider.api_key_env = None
    good = AIModel(provider_id=provider.id, slug='example/good', display_name='Audio <Model>',
                   category='text', capabilities='text', is_free=True, allowed_plans='', enabled=True)
    disabled = AIModel(provider_id=provider.id, slug='example/disabled', display_name='Disabled',
                       category='text', capabilities='text', is_free=True, allowed_plans='', enabled=False)
    paid = AIModel(provider_id=provider.id, slug='example/paid', display_name='Paid',
                   category='text', capabilities='text', is_free=False, allowed_plans='', enabled=True)
    session.add_all([good, disabled, paid])
    user = await user_factory(user_id=86411, credits='22')
    await session.commit()
    fetch = AsyncMock(return_value={'example/good': item(['audio', 'text']),
                                    'example/disabled': item(['audio']),
                                    'example/paid': item(['audio']),
                                    'example/not-registered': item(['audio'])})
    monkeypatch.setattr(polza_catalog, 'fetch_catalog', fetch)
    result = await check(session, user, settings)
    assert result.names == ('Audio <Model>',) and result.inspected == 1
    assert user.credits == 22
    fetch.assert_awaited_once_with('fake-test-key')


async def test_does_not_send_key_when_provider_url_is_unsafe(monkeypatch):
    from app.ai import registry
    from app.services import audio_model_check
    provider = SimpleNamespace(id=1, name='polza', base_url='http://evil.invalid', enabled=True)
    model = SimpleNamespace(display_name='example', slug='example/good')
    monkeypatch.setattr(registry, 'usable_models', AsyncMock(return_value=[(model, provider)]))
    monkeypatch.setattr(audio_model_check, 'effective_plan', lambda *_: SimpleNamespace(value='free'))
    fetch = AsyncMock()
    monkeypatch.setattr(polza_catalog, 'fetch_catalog', fetch)
    result = await check(None, None, None)
    assert result.reason == 'unavailable'
    fetch.assert_not_awaited()


async def test_catalog_failure_is_not_claimed_as_no_audio(monkeypatch):
    from app.ai import registry
    from app.services import audio_model_check
    provider = SimpleNamespace(id=1, name='polza', base_url='https://polza.ai/api/v1')
    monkeypatch.setattr(registry, 'usable_models', AsyncMock(return_value=[(SimpleNamespace(), provider)]))
    monkeypatch.setattr(registry, 'resolve_key', lambda *_: 'fake-test-key')
    monkeypatch.setattr(audio_model_check, 'effective_plan', lambda *_: SimpleNamespace(value='free'))
    monkeypatch.setattr(polza_catalog, 'fetch_catalog', AsyncMock(side_effect=polza_catalog.CatalogError()))
    assert (await check(None, None, None)).reason == 'unavailable'


async def test_screen_reports_advertised_not_active_and_escapes_name(session, user_factory, monkeypatch):
    from app.handlers.media import check_voice_models
    from app.services import audio_model_check
    user = await user_factory(user_id=86412)
    result = audio_model_check.AudioModelCheck(('A < B',), 1)
    monkeypatch.setattr(audio_model_check, 'check', AsyncMock(return_value=result))
    cb = SimpleNamespace(answer=AsyncMock(), message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()))
    await check_voice_models(cb, session, user, SimpleNamespace())
    shown = cb.message.edit_text.await_args.args[0]
    assert 'A &lt; B' in shown and 'ещё не подключена' in shown
    assert 'платные запросы не отправлялись' in shown


async def test_screen_distinguishes_catalog_rates_from_live_verification(session, user_factory, monkeypatch):
    from app.handlers.media import check_voice_models
    from app.services import audio_model_check
    user = await user_factory(user_id=86413)
    result = audio_model_check.AudioModelCheck(('Audio model', 'Other model'), 2, priced_names=('Audio model',))
    monkeypatch.setattr(audio_model_check, 'check', AsyncMock(return_value=result))
    cb = SimpleNamespace(answer=AsyncMock(), message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()))
    await check_voice_models(cb, session, user, SimpleNamespace())
    shown = cb.message.edit_text.await_args.args[0]
    assert 'Audio model — есть аудиотариф в каталоге' in shown
    assert 'Other model — есть аудиотариф' not in shown
    assert 'не означает, что итоговая стоимость проверена' in shown
    assert 'ещё не подключена' in shown
