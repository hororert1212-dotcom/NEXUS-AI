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
    added, updated, skipped = await catalog.sync_recommended(session, polza, {slug1: record(slug1), slug2: record(slug2)}, 42)
    assert added == [slug2] and slug1 in skipped and not updated
    model = (await session.execute(select(AIModel).where(AIModel.slug == slug2))).scalar_one()
    model.enabled = False
    await session.flush()
    added, updated, skipped = await catalog.sync_recommended(session, polza, {slug2: record(slug2, prompt_per_million='9')}, 42)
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
                    allowed_plans='trial,premium,pro', price_in=0, price_out=0, enabled=True)
    session.add(model)
    await session.flush()
    await set_value(session, f'polza_rub_in:{model.id}', '1')
    await set_value(session, f'polza_rub_out:{model.id}', '1')
    user = await user_factory(user_id=145678, plan='premium', credits='1000')
    await session.commit()
    fake = fake_provider_factory(reply='Ответ')
    monkeypatch.setattr(catalog, 'fetch_catalog', AsyncMock(return_value={slug: record(slug)}))

    outcome = await chat_service.handle_text(session, user, settings, 'Привет', preferred_slug=slug, require_preferred=True)
    assert outcome.ok
    assert fake.calls[0][0] == slug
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
