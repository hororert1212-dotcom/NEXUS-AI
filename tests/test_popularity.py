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
