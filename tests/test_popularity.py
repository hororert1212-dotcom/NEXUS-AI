"""Рейтинг каталога Polza; реальные сетевые вызовы в тестах отсутствуют."""
import httpx
import pytest
from types import SimpleNamespace
from decimal import Decimal
from unittest.mock import AsyncMock

from app.ai import polza_catalog


@pytest.mark.asyncio
async def test_fetch_popularity_paginates_without_credentials(monkeypatch):
    calls = []
    class Client:
        def __init__(self, **kwargs):
            assert kwargs['follow_redirects'] is False
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, url, **kwargs):
            calls.append((url, kwargs))
            page = kwargs['params']['page']
            ids = ['v/most', 'v/second'] if page == 1 else ['v/third']
            return httpx.Response(200, request=httpx.Request('GET', url), json={
                'data': [{'id': slug} for slug in ids],
                'meta': {'page': page, 'total': 3, 'totalPages': 2},
            })
    monkeypatch.setattr(polza_catalog.httpx, 'AsyncClient', Client)
    assert await polza_catalog.fetch_popularity() == ['v/most', 'v/second', 'v/third']
    assert len(calls) == 2
    for url, kwargs in calls:
        assert url == 'https://polza.ai/api/v1/models/catalog'
        assert kwargs['params']['sortBy'] == 'popular'
        assert kwargs['params']['sortOrder'] == 'desc'
        assert 'Authorization' not in kwargs['headers']


@pytest.mark.asyncio
async def test_fetch_popularity_rejects_incomplete_or_duplicate_response(monkeypatch):
    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, url, **kwargs):
            return httpx.Response(200, request=httpx.Request('GET', url), json={
                'data': [{'id': 'v/duplicate'}],
                'meta': {'page': kwargs['params']['page'], 'total': 2, 'totalPages': 2},
            })
    monkeypatch.setattr(polza_catalog.httpx, 'AsyncClient', Client)
    with pytest.raises(polza_catalog.CatalogError):
        await polza_catalog.fetch_popularity()


@pytest.mark.asyncio
async def test_popularity_saved_and_loaded(session):
    await polza_catalog.save_popularity(session, ['one', 'two'], 42)
    ranks, timestamp = await polza_catalog.load_popularity(session)
    assert ranks == {'one': 0, 'two': 1}
    assert timestamp


@pytest.mark.asyncio
async def test_sort_uses_polza_not_bot_request_counts(monkeypatch):
    from app.handlers import chat
    from app.services import limits
    provider = SimpleNamespace(name='other', base_url='https://example.test')
    def model(mid, slug, count):
        return SimpleNamespace(id=mid, display_name=slug, slug=slug, status='ok',
                               last_used_at=None, last_error=None, price_in=Decimal('1'),
                               price_out=Decimal('2'), requests_total=count)
    rows = [(model(1, 'v/bot_favorite', 999), provider, True, True),
            (model(2, 'v/polza_favorite', 0), provider, True, True),
            (model(3, 'v/unknown', 9999), provider, True, True)]
    monkeypatch.setattr(chat.ai_router, 'list_for_user', AsyncMock(return_value=rows))
    monkeypatch.setattr(limits, 'effective_plan', lambda *args: SimpleNamespace(value='premium'))
    monkeypatch.setattr('app.ai.pricing.model_credit_rate', AsyncMock(return_value=Decimal('1')))
    monkeypatch.setattr(polza_catalog, 'load_popularity', AsyncMock(return_value=({'v/polza_favorite': 0, 'v/bot_favorite': 1}, '2026-12-19T12:00:00+00:00')))
    seen = []
    monkeypatch.setattr(chat, 'models_list_kb', lambda rows, *args: seen.extend(rows))
    event = SimpleNamespace(answer=AsyncMock())
    await chat._show_models(event, None, None, SimpleNamespace(), 0)
    assert [r[0] for r in seen] == [2, 1, 3]
    assert 'это не мировой рейтинг' in event.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_catalog_update_keeps_last_ranking_on_failure(session, user_factory, settings, monkeypatch):
    from sqlalchemy import select
    from app.admin import providers
    from app.database.models import Provider
    from app.ai.polza_catalog import save_popularity, load_popularity
    owner = await user_factory(user_id=settings.owner_id)
    provider = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    provider.api_key = 'fake-key'
    provider.api_key_env = None
    await save_popularity(session, ['v/old'], owner.telegram_id)
    await session.commit()
    old = await load_popularity(session)
    monkeypatch.setattr(polza_catalog, 'fetch_catalog', AsyncMock(return_value={}))
    monkeypatch.setattr(polza_catalog, 'fetch_popularity', AsyncMock(side_effect=polza_catalog.CatalogError()))
    callback = SimpleNamespace(data=f'a:api:{provider.id}:polza_sync', answer=AsyncMock(),
                               message=SimpleNamespace(answer=AsyncMock()))
    await providers.cb_api(callback, session, owner, settings, None)
    assert await load_popularity(session) == old
    assert 'Рейтинг популярности не обновлён' in callback.message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_top20_then_rest_each_sorted_by_price_and_top_group(monkeypatch):
    from app.handlers import chat
    from app.services import limits
    from app.ai import model_sort
    provider = SimpleNamespace(name='other', base_url='https://example.test')
    entries, rates = [], {}
    for i in range(1, 26):
        slug = f'vendor/m{i:02d}'
        model = SimpleNamespace(id=i, display_name=slug, slug=slug, status='ok',
                                last_used_at=None, last_error=None, price_in=Decimal('1'),
                                price_out=Decimal('2'))
        entries.append((model, provider, True, True))
        # Непопулярные дешевле всех, но должны идти после топ-20.
        rates[slug] = Decimal(21 - i) if i <= 20 else Decimal(i - 20) / 100
    ranks = {entry[0].slug: index for index, entry in enumerate(entries)}
    async def rate(session, model): return rates[model.slug]
    monkeypatch.setattr(chat.ai_router, 'list_for_user', AsyncMock(return_value=entries))
    monkeypatch.setattr(limits, 'effective_plan', lambda *args: SimpleNamespace(value='premium'))
    monkeypatch.setattr('app.ai.pricing.model_credit_rate', rate)
    monkeypatch.setattr(model_sort, 'model_credit_rate', rate)
    monkeypatch.setattr(polza_catalog, 'load_popularity', AsyncMock(return_value=(ranks, '2026-12-19T12:00:00+00:00')))
    seen = []
    monkeypatch.setattr(chat, 'models_list_kb', lambda rows, *args: seen.extend(rows))
    event = SimpleNamespace(answer=AsyncMock())
    for page in range(4):
        await chat._show_models(event, None, None, SimpleNamespace(), page, 'input')
    assert [row[0] for row in seen] == list(range(20, 0, -1)) + list(range(21, 26))
    assert 'затем остальные' in event.answer.await_args.args[0]

    seen.clear()
    for page in range(3):
        await chat._show_models(event, None, None, SimpleNamespace(), page, 'default', 'popular')
    assert [row[0] for row in seen] == list(range(1, 21))
    assert 'Найдено: 20' in event.answer.await_args.args[0]

    # Поиск не пересчитывает топ и не продвигает непопулярную модель в группу.
    seen.clear()
    await chat._show_models(event, None, None, SimpleNamespace(), 0, 'default', 'popular', 'm25')
    assert seen == []


def test_top20_ignores_unavailable_and_unknown():
    from app.ai.model_sort import top_popular_ids
    entries = []
    for i in range(25):
        model = SimpleNamespace(id=i, slug=f'v/{i}', status='ok')
        entries.append((model, None, i != 0, True))
    ranks = {f'v/{i}': i for i in range(24)}
    assert top_popular_ids(entries, ranks) == set(range(1, 21))


@pytest.mark.asyncio
async def test_no_popularity_ranking_has_empty_top_and_cost_sort(monkeypatch):
    from app.handlers import chat
    from app.services import limits
    from app.ai import model_sort
    provider = SimpleNamespace(name='other', base_url='https://example.test')
    def item(i):
        model = SimpleNamespace(id=i, display_name=str(i), slug=str(i), status='ok', last_used_at=None,
                                last_error=None, price_in=Decimal('1'), price_out=Decimal('1'))
        return (model, provider, True, True)
    entries = [item(3), item(1), item(2)]
    async def rate(session, model): return Decimal(model.id)
    monkeypatch.setattr(chat.ai_router, 'list_for_user', AsyncMock(return_value=entries))
    monkeypatch.setattr(limits, 'effective_plan', lambda *args: SimpleNamespace(value='premium'))
    monkeypatch.setattr('app.ai.pricing.model_credit_rate', rate)
    monkeypatch.setattr(model_sort, 'model_credit_rate', rate)
    monkeypatch.setattr(polza_catalog, 'load_popularity', AsyncMock(return_value=({}, None)))
    seen = []
    monkeypatch.setattr(chat, 'models_list_kb', lambda rows, *args: seen.extend(rows))
    event = SimpleNamespace(answer=AsyncMock())
    await chat._show_models(event, None, None, SimpleNamespace(), 0, 'input')
    assert [r[0] for r in seen] == [1, 2, 3]
    assert 'Рейтинг Polza не загружен' in event.answer.await_args.args[0]
    seen.clear()
    await chat._show_models(event, None, None, SimpleNamespace(), 0, group='popular')
    assert not seen
    assert 'обновите каталог Polza' in event.answer.await_args.args[0]
