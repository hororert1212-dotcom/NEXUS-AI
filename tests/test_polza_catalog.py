from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app.ai import polza_catalog as catalog
from app.ai.model_sort import sort_entries
from app.database.models import AIModel, Provider


def record(slug=catalog.RECOMMENDED[0], **pricing):
    p = {'currency': 'RUB', 'prompt_per_million': '5', 'completion_per_million': '10'}
    p.update(pricing)
    return {'id': slug, 'name': 'Модель', 'type': 'chat', 'architecture': {'input_modalities': ['text'], 'output_modalities': ['text']}, 'top_provider': {'pricing': p}}


def test_parse_and_conservative_provider_rate():
    item = record()
    item['providers'] = [{'pricing': {'currency': 'RUB', 'prompt_per_million': '7', 'completion_per_million': '12'}}]
    rate = catalog.parse_model(item).rate
    assert rate.input_rub_per_million == Decimal('7')
    assert rate.output_rub_per_million == Decimal('12')


@pytest.mark.parametrize('changes', [
    {'per_request': '0.1'}, {'request_per_thousand': '1'}, {'internal_reasoning_per_million': '2'},
    {'overrides': [{'prompt_per_million': '20'}]}, {'tiers': [{'cost_rub': '1'}]},
    {'input_cache_write_per_million': '100'}, {'prompt_per_million': 'NaN'}, {'currency': 'USD'},
])
def test_unsafe_extra_fees_are_rejected(changes):
    with pytest.raises(catalog.CatalogError):
        catalog.parse_model(record(**changes))


@pytest.mark.asyncio
async def test_sync_does_not_hijack_another_provider_or_reset_admin_settings(session):
    polza = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    other = (await session.execute(select(Provider).where(Provider.name == 'openai'))).scalar_one()
    slug1, slug2 = catalog.RECOMMENDED[:2]
    session.add(AIModel(provider_id=other.id, slug=slug1, display_name='Существующая', category='text', capabilities='text', price_in=1, price_out=1))
    await session.flush()
    added, updated, skipped = await catalog.sync_catalog(session, polza, {slug1: record(slug1), slug2: record(slug2)}, 42)
    assert added == [slug2] and slug1 in skipped and not updated
    model = (await session.execute(select(AIModel).where(AIModel.slug == slug2))).scalar_one()
    model.enabled = False
    await session.flush()
    added, updated, skipped = await catalog.sync_catalog(session, polza, {slug2: record(slug2, prompt_per_million='9')}, 42)
    assert updated == [slug2] and not model.enabled
    assert (await session.get(Provider, other.id)).id == other.id


@pytest.mark.asyncio
async def test_fetch_catalog_uses_fixed_url_and_never_follows_redirect(monkeypatch):
    seen = []
    class Client:
        def __init__(self, **kwargs):
            assert kwargs['follow_redirects'] is False
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, url, **kwargs):
            seen.append(url)
            return httpx.Response(200, json={'data': [record()]}, request=httpx.Request('GET', url))
    monkeypatch.setattr(catalog.httpx, 'AsyncClient', Client)
    result = await catalog.fetch_catalog('fake-test-key')
    assert catalog.RECOMMENDED[0] in result
    assert seen == ['https://polza.ai/api/v1/models']


@pytest.mark.asyncio
async def test_sort_by_cost_with_unknown_last(monkeypatch):
    from app.ai import model_sort
    models = [(SimpleNamespace(display_name=x, slug=x),) for x in ['дорого', 'нет цены', 'дёшево']]
    async def rate(session, model):
        if model.slug == 'нет цены':
            raise model_sort.PricingConfigurationError()
        return Decimal('3') if model.slug == 'дорого' else Decimal('1')
    monkeypatch.setattr(model_sort, 'model_credit_rate', rate)
    sorted_rows = await sort_entries(None, models, SimpleNamespace(), 'input')
    assert [r[0].slug for r in sorted_rows] == ['дёшево', 'дорого', 'нет цены']


@pytest.mark.asyncio
async def test_catalog_failure_blocks_chat_before_reservation(monkeypatch):
    from app.services import chat_service
    from app.ai.pricing import PolzaRate
    provider = SimpleNamespace(name='polza', base_url='https://polza.ai/api/v1')
    model = SimpleNamespace(id=10, provider_id=1, slug=catalog.RECOMMENDED[0])
    monkeypatch.setattr(chat_service.router, 'pick_model', AsyncMock(return_value=(model, provider, None)))
    monkeypatch.setattr(chat_service.pricing, 'model_credit_rate', AsyncMock(return_value=PolzaRate(Decimal('5'), Decimal('10'))))
    monkeypatch.setattr(chat_service.registry, 'resolve_key', lambda *args: 'fake-key')
    monkeypatch.setattr(catalog, 'fetch_catalog', AsyncMock(side_effect=catalog.CatalogError()))
    reserve = AsyncMock()
    monkeypatch.setattr(chat_service.limits_service, 'reserve', reserve)
    monkeypatch.setattr(chat_service.limits_service, 'effective_plan', lambda *args: SimpleNamespace(value='pro'))
    result = await chat_service.handle_text(SimpleNamespace(), SimpleNamespace(telegram_id=1), SimpleNamespace(), 'Привет')
    assert result.error_kind == 'pricing_unconfigured'
    reserve.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_flow_uses_fresh_catalog_price_and_charges_usage(
    session, user_factory, settings, fake_provider_factory, monkeypatch
):
    from app.ai.pricing import model_credit_rate
    from app.services import chat_service
    from app.services.settings_service import set_value

    provider = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    provider.enabled = True
    provider.api_key = 'fake-key-only'
    provider.api_key_env = None
    slug = catalog.RECOMMENDED[0]
    model = AIModel(provider_id=provider.id, slug=slug, display_name='Polza test',
                    category='text', capabilities='text', is_free=False,
                    allowed_plans='trial,premium,pro', price_in=0, price_out=0, enabled=True, max_output=512)
    session.add(model)
    await session.flush()
    await set_value(session, f'polza_rub_in:{model.id}', '1')
    await set_value(session, f'polza_rub_out:{model.id}', '1')
    user = await user_factory(user_id=145678, plan='premium', credits='1000')
    await session.commit()
    fake = fake_provider_factory(reply='Ответ')
    fake.chat = AsyncMock(wraps=fake.chat)
    monkeypatch.setattr(catalog, 'fetch_catalog', AsyncMock(return_value={slug: record(slug)}))

    outcome = await chat_service.handle_text(session, user, settings, 'Привет', preferred_slug=slug, require_preferred=True)
    assert outcome.ok
    assert fake.calls[0][0] == slug
    assert fake.chat.await_args.kwargs['max_tokens'] == 512
    assert model.status == 'ok'
    await session.refresh(user)
    # 100 входных и 50 выходных токенов: (0.001 ₽) × 3000 / (1.66 × 0.8).
    assert user.credits == Decimal('997.740')
    # Предварительно сохранённая цена не перезаписывается при запросе.
    assert (await model_credit_rate(session, model)).input_rub_per_million == Decimal('1')


@pytest.mark.asyncio
async def test_balance_endpoint_requires_amount(monkeypatch):
    body = {'error': 'invalid'}
    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, url, **kwargs):
            return httpx.Response(200, json=body, request=httpx.Request('GET', url))
    monkeypatch.setattr(catalog.httpx, 'AsyncClient', Client)
    with pytest.raises(catalog.CatalogError):
        await catalog.verify_key('fake-key')
    body.clear()
    body['amount'] = '1250.50'
    await catalog.verify_key('fake-key')


@pytest.mark.asyncio
async def test_sync_imports_all_supported_and_explains_skipped(session):
    provider = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    new_slug = 'example/' + 'model-' * 12
    bad_slug = 'example/expensive-reasoning'
    nonchat = record('example/image')
    nonchat['type'] = 'image'
    data = {new_slug: record(new_slug), bad_slug: record(bad_slug, internal_reasoning_per_million='50'), 'example/image': nonchat}
    added, updated, skipped = await catalog.sync_catalog(session, provider, data, 42)
    assert added == [new_slug]
    assert skipped[bad_slug] == 'Дополнительная или условная тарификация'
    assert skipped['example/image'] == 'Не текстовая модель'
    assert skipped[catalog.RECOMMENDED[2]] == 'нет в каталоге Polza'
    summary = catalog.sync_summary(added, updated, skipped)
    assert 'Добавлено: 1' in summary and 'Дополнительная или условная тарификация' in summary
    assert (await session.execute(select(AIModel).where(AIModel.slug == new_slug))).scalar_one().provider_id == provider.id


def test_model_button_uses_short_id_even_for_long_slug():
    from app.keyboards.user import models_list_kb
    kb = models_list_kb([(123, 'Очень длинное название', True, True, False)], 0, 1)
    assert kb.inline_keyboard[0][0].callback_data == 'c:pickid:123'


def test_rank_verified_before_unchecked_and_unavailable():
    from app.ai.model_sort import availability_rank
    checked = SimpleNamespace(status='ok', last_used_at=None, last_error=None)
    unchecked = SimpleNamespace(status='unconfigured', last_used_at=None, last_error=None)
    failed = SimpleNamespace(status='down', last_used_at=None, last_error='auth')
    assert availability_rank(checked, True) < availability_rank(unchecked, True) < availability_rank(failed, False)


@pytest.mark.asyncio
async def test_choosing_long_slug_by_id_preserves_full_model_id(session, user_factory, settings, monkeypatch):
    from app.handlers import chat
    from unittest.mock import AsyncMock
    provider = (await session.execute(select(Provider).where(Provider.name == 'openai'))).scalar_one()
    model = AIModel(provider_id=provider.id, slug='example/' + 'long-model-' * 8, display_name='Длинная модель',
                    category='text', capabilities='text', is_free=False, allowed_plans='trial,premium,pro',
                    price_in=1, price_out=1, enabled=True, status='unconfigured')
    session.add(model)
    user = await user_factory(user_id=90132, plan='premium', credits='1000')
    await session.commit()
    callback = SimpleNamespace(data=f'c:pickid:{model.id}', answer=AsyncMock())
    monkeypatch.setattr(chat, '_show_chat', AsyncMock())
    await chat.cb_pick_model(callback, session, user, settings)
    from app.ai.history import get_or_create_active
    dialog = await get_or_create_active(session, user)
    assert dialog.model_slug == model.slug
    chat._show_chat.assert_awaited_once()


@pytest.mark.asyncio
async def test_user_list_prioritizes_working_then_available_preserving_sort(monkeypatch):
    from app.handlers import chat
    from app.services import limits
    provider = SimpleNamespace(name='other', base_url='https://example.test')
    def model(mid, name, status):
        return SimpleNamespace(id=mid, display_name=name, slug=name, status=status, last_used_at=None,
                               last_error=None, price_in=Decimal('1'), price_out=Decimal('2'))
    entries = [(model(1, 'А неизвестна', 'unconfigured'), provider, True, True),
               (model(2, 'Я работает', 'ok'), provider, True, True),
               (model(3, 'Б отключена', 'down'), provider, False, True),
               (model(4, 'В доступна', 'unconfigured'), provider, True, True)]
    monkeypatch.setattr(chat.ai_router, 'list_for_user', AsyncMock(return_value=entries))
    monkeypatch.setattr(limits, 'effective_plan', lambda *args: SimpleNamespace(value='premium'))
    monkeypatch.setattr('app.ai.pricing.model_credit_rate', AsyncMock(return_value=Decimal('1')))
    monkeypatch.setattr('app.ai.polza_catalog.load_popularity', AsyncMock(return_value=({}, None)))
    seen = []
    def keyboard(rows, *args):
        seen.extend(rows)
        return None
    monkeypatch.setattr(chat, 'models_list_kb', keyboard)
    event = SimpleNamespace(answer=AsyncMock())
    await chat._show_models(event, None, None, SimpleNamespace(), 0, 'name')
    assert [row[0] for row in seen] == [2, 1, 4, 3]
    assert seen[0][4] is True and seen[1][4] is False


async def test_unsupported_catalog_change_blocks_old_rate_without_deleting_settings(session):
    from app.ai.pricing import model_credit_rate, PricingConfigurationError
    from app.services.settings_service import get_raw
    provider = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    slug = 'example/catalog-change'
    await catalog.sync_catalog(session, provider, {slug: record(slug)}, 42)
    model = (await session.execute(select(AIModel).where(AIModel.slug == slug))).scalar_one()
    assert await model_credit_rate(session, model)
    await catalog.sync_catalog(session, provider, {slug: record(slug, overrides=[{'prompt_per_million': '100'}])}, 42)
    assert await get_raw(session, f'polza_rub_in:{model.id}') == '5'
    with pytest.raises(PricingConfigurationError):
        await model_credit_rate(session, model)
    await catalog.sync_catalog(session, provider, {slug: record(slug)}, 42)
    assert await model_credit_rate(session, model)
