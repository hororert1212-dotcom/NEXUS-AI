"""Проверка контракта на подставном HTTP, реальные платные запросы отсутствуют."""
from decimal import Decimal
import httpx
import pytest
from sqlalchemy import select

from app.database.models import MediaBillingJob, Provider
from app.services import polza_image as image


def catalog(price='3.00'):
    return {'data': [{'id': image.MODELS['seed'].slug, 'type': 'image', 'providers': [
        {'name': 'mie', 'pricing': {'currency': 'RUB', 'per_request': price}}]}]}


def test_catalog_rejects_ambiguous_prices():
    assert image.validate_catalog(catalog(), image.MODELS['seed']) == Decimal('3')
    for value in ('3.01', 'NaN', '-1', '0'):
        with pytest.raises(image.ImageError):
            image.validate_catalog(catalog(value), image.MODELS['seed'])
    value = catalog()
    value['data'][0]['providers'][0]['pricing']['image_per_million'] = '1'
    with pytest.raises(image.ImageError):
        image.validate_catalog(value, image.MODELS['seed'])
    del value['data'][0]['providers']
    with pytest.raises(image.ImageError):
        image.validate_catalog(value, image.MODELS['seed'])


def test_output_links_only_polza_https_and_usage_required():
    assert image.output_url({'data': [{'url': 'https://storage.polza.ai/img.png'}]})
    for url in ('http://storage.polza.ai/img', 'https://storage.polza.ai.evil.invalid/x',
                'https://evil.invalid/x', 'https://user@storage.polza.ai/x', 'https://127.0.0.1/x'):
        assert image.output_url({'data': [{'url': url}]}) is None
    assert image.usage_cost({'usage': {'cost_rub': '3'}}) == Decimal('3')
    for value in (True, '-1', 'NaN', None):
        assert image.usage_cost({'usage': {'cost_rub': value}}) is None
    assert image.usage_cost({}) is None


async def prepare(session, user_factory, settings):
    user = await user_factory(user_id=settings.owner_id, credits='10000')
    provider = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    provider.enabled = True
    provider.api_key = 'fake-key'
    provider.api_key_env = None
    provider.base_url = 'https://polza.ai/api/v1'
    await session.commit()
    return user


def use_transport(monkeypatch, handler):
    real_client = httpx.AsyncClient
    monkeypatch.setattr(image.httpx, 'AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))


async def test_one_post_then_poll_and_charge_once(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    requests = []
    def handler(request):
        requests.append((request.method, request.url.path))
        if request.method == 'POST':
            body = __import__('json').loads(request.content)
            assert body['model'] == image.MODELS['seed'].slug and body['input']['max_images'] == 1
            assert body['provider']['allow_fallbacks'] is False
            return httpx.Response(200, json={'id': 'gen_123', 'status': 'pending'})
        if '/models/' in request.url.path:
            return httpx.Response(200, json=catalog())
        return httpx.Response(200, json={'id': 'gen_123', 'status': 'completed',
                'data': [{'url': 'https://storage.polza.ai/result.png'}], 'usage': {'cost_rub': 2}})
    use_transport(monkeypatch, handler)
    job_id = 'a' * 32
    assert await image.start(session, user, settings, 'кот', job_id, model_key='seed') == ('processing', None)
    status, url = await image.check(session, user.telegram_id, settings, job_id)
    assert status == 'completed' and url.endswith('/result.png')
    await session.refresh(user)
    assert user.credits == Decimal('10000') - image.media_billing.rub_to_nc(2)
    status, url = await image.check(session, user.telegram_id, settings, job_id)
    assert status == 'settled' and url.endswith('/result.png')
    await session.refresh(user)
    assert user.credits == Decimal('10000') - image.media_billing.rub_to_nc(2)
    assert sum(method == 'POST' for method, _ in requests) == 1


async def test_timeout_keeps_reserve_and_never_retries(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    requests = []
    def handler(request):
        requests.append(request.method)
        if request.method == 'GET':
            return httpx.Response(200, json=catalog())
        raise httpx.ReadTimeout('simulated')
    use_transport(monkeypatch, handler)
    job_id = 'b' * 32
    assert await image.start(session, user, settings, 'кот', job_id, model_key='seed') == ('review', None)
    assert await image.check(session, user.telegram_id, settings, job_id) == ('review', None)
    job = await session.get(MediaBillingJob, job_id, populate_existing=True)
    assert job.status == 'review'
    await session.refresh(user)
    assert user.credits == Decimal('10000') - image.media_billing.rub_to_nc(3)
    assert requests.count('POST') == 1


async def test_missing_usage_keeps_reserve(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, json=catalog())
        return httpx.Response(200, json={'id': 'gen_456', 'status': 'completed',
            'data': [{'url': 'https://storage.polza.ai/result.png'}]})
    use_transport(monkeypatch, handler)
    job_id = 'c' * 32
    status, url = await image.start(session, user, settings, 'кот', job_id, model_key='seed')
    assert status == 'review' and url.endswith('/result.png')
    await session.refresh(user)
    assert user.credits == Decimal('10000') - image.media_billing.rub_to_nc(3)


async def test_price_unknown_does_not_send_or_reserve(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    requests = []
    def handler(request):
        requests.append(request.method)
        return httpx.Response(200, json=catalog('5'))
    use_transport(monkeypatch, handler)
    with pytest.raises(image.ImageError):
        await image.start(session, user, settings, 'кот', 'd' * 32, model_key='seed')
    assert requests == ['GET']
    assert await session.get(MediaBillingJob, 'd' * 32) is None
    await session.refresh(user)
    assert user.credits == 10000


async def test_completion_without_output_link_never_uses_untrusted_url(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, json=catalog())
        return httpx.Response(200, json={'id': 'gen_999', 'status': 'completed',
            'data': [{'url': 'http://localhost/private'}], 'usage': {'cost_rub': 1}})
    use_transport(monkeypatch, handler)
    assert await image.start(session, user, settings, 'кот', 'e' * 32, model_key='seed') == ('completed', None)


async def test_ownership_check_blocks_other_users(session, user_factory, settings):
    from app.services import media_billing
    user = await user_factory(user_id=settings.owner_id, credits='100')
    await media_billing.reserve(session, job_id='f' * 32, user_id=user.telegram_id, kind='image', amount=Decimal('5'))
    await session.commit()
    with pytest.raises(image.ImageError):
        await image.check(session, user.telegram_id + 1, settings, 'f' * 32)


async def test_overrun_enters_review_instead_of_unauthorized_extra_charge(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, json=catalog())
        return httpx.Response(200, json={'id': 'gen_777', 'status': 'completed',
            'data': [{'url': 'https://storage.polza.ai/result.png'}], 'usage': {'cost_rub': 4}})
    use_transport(monkeypatch, handler)
    status, url = await image.start(session, user, settings, 'кот', '1' * 32, model_key='seed')
    assert status == 'review' and url
    await session.refresh(user)
    assert user.credits == Decimal('10000') - image.media_billing.rub_to_nc(3)


def z_catalog(price='1.40'):
    return {'id': image.MODELS['z'].slug, 'type': 'image', 'providers': [
        {'name': 'mie', 'pricing': {'currency': 'RUB', 'per_request': price}}]}


async def test_cheaper_model_uses_its_own_catalog_and_smaller_reserve(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    requests = []
    def handler(request):
        requests.append((request.method, request.url.path))
        if request.method == 'GET':
            assert request.url.path == '/api/v1/models/tongyi-mai/z-image'
            return httpx.Response(200, json=z_catalog())
        body = __import__('json').loads(request.content)
        assert body['model'] == 'tongyi-mai/z-image'
        assert body['input']['aspect_ratio'] == '1:1'
        assert 'image_resolution' not in body['input']
        assert body['provider']['max_price']['request'] == 1.4
        assert body['provider']['only'] == ['mie'] and body['provider']['allow_fallbacks'] is False
        return httpx.Response(200, json={'id': 'gen_z1', 'status': 'pending'})
    use_transport(monkeypatch, handler)
    job_id = '2' * 32
    assert await image.start(session, user, settings, 'кот', job_id) == ('processing', None)
    job = await session.get(MediaBillingJob, job_id, populate_existing=True)
    assert job.reserved_nc == image.media_billing.rub_to_nc('1.4')
    await session.refresh(user)
    assert user.credits == Decimal('10000') - image.media_billing.rub_to_nc('1.4')
    assert [method for method, _ in requests] == ['GET', 'POST']


async def test_cheaper_model_price_increase_fails_closed(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    requests = []
    def handler(request):
        requests.append(request.method)
        return httpx.Response(200, json=z_catalog('1.41'))
    use_transport(monkeypatch, handler)
    with pytest.raises(image.ImageError):
        await image.start(session, user, settings, 'кот', '3' * 32, model_key='z')
    assert requests == ['GET']
    assert await session.get(MediaBillingJob, '3' * 32) is None


async def test_unsupported_model_key_cannot_reach_network(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    requests = []
    def handler(request):
        requests.append(request.method)
        return httpx.Response(200, json=z_catalog())
    use_transport(monkeypatch, handler)
    with pytest.raises(image.ImageError):
        await image.start(session, user, settings, 'кот', '4' * 32, model_key='../../unknown')
    assert requests == []
