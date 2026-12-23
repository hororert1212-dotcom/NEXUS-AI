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
    assert image.output_url({'data': {'url': 'https://s3.polza.ai/result.png'}}) == 'https://s3.polza.ai/result.png'
    assert image.output_url({'data': {'url': 'https://evil.invalid/x'}}) is None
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
    assert await image.start(session, user, settings, 'кот', job_id, model_key='z') == ('processing', None)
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


def flux_catalog(cost='1.20'):
    return {'id': image.MODELS['flux'].slug, 'name': 'FLUX', 'type': 'image',
            'providers': [{'name': 'mie', 'pricing': {'currency': 'RUB', 'unitParam': 'max_images',
                'tiers': [{'conditions': [], 'cost_rub': '4.875'},
                          {'conditions': ['image_resolution=1K'], 'cost_rub': cost},
                          {'conditions': ['image_resolution=2K'], 'cost_rub': '1.875'},
                          {'conditions': ['image_resolution=4K'], 'cost_rub': '4.875'}]}}]}


def dynamic_item(slug='test/model', price='2.00', name='Test model'):
    return {'id': slug, 'name': name, 'type': 'image', 'endpoints': ['/api/v1/media'],
            'providers': [{'name': 'testprovider', 'pricing': {'currency': 'RUB', 'per_request': price},
                'parameters': {'prompt': {'required': True, 'max_length': 1000},
                               'aspect_ratio': {'values': ['1:1']},
                               'max_images': {'min': 1, 'max': 1}, 'images': {'min': 0, 'max': 0}}}]}


def test_catalog_sorts_known_prices_and_unknown_last_and_limits_launch():
    unsupported = dynamic_item('test/tiers', name='Tiered')
    unsupported['providers'][0]['pricing'] = {'currency': 'RUB', 'tiers': [
        {'conditions': ['unknown=yes'], 'cost_rub': '0.50'}]}
    unknown = dynamic_item('test/token', name='Unknown')
    unknown['providers'][0]['pricing'] = {'currency': 'RUB', 'image_output_per_million': '7'}
    body = {'data': [unknown, dynamic_item(), z_catalog(), flux_catalog(), unsupported]}
    entries = image.parse_image_catalog(body)
    assert [e.slug for e in entries] == ['test/tiers', image.MODELS['flux'].slug, image.MODELS['z'].slug, 'test/model', 'test/token']
    assert entries[0].conditional and entries[0].model is None
    assert entries[1].model == image.MODELS['flux']
    assert entries[2].model == image.MODELS['z']
    assert entries[3].model.dynamic and entries[3].model.max_rub == Decimal('2')
    assert entries[4].starting_rub is None and entries[4].model is None


def test_flux_rejects_new_or_ambiguous_tiers():
    model = image.MODELS['flux']
    assert image.validate_catalog(flux_catalog(), model) == Decimal('1.2')
    for mutation in ('over', 'unknown', 'missing', 'duplicate', 'extra_charge'):
        body = flux_catalog('1.21' if mutation == 'over' else '1.20')
        pricing = body['providers'][0]['pricing']
        if mutation == 'unknown':
            pricing['tiers'][1]['conditions'].append('quality=high')
        elif mutation == 'missing':
            pricing['tiers'].pop()
        elif mutation == 'duplicate':
            pricing['tiers'][0]['conditions'] = ['image_resolution=1K']
        elif mutation == 'extra_charge':
            pricing['per_request'] = '0.5'
        with pytest.raises(image.ImageError):
            image.validate_catalog(body, model)


async def test_flux_one_image_price_and_payload(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, json=flux_catalog())
        payload = __import__('json').loads(request.content)
        assert payload['model'] == image.MODELS['flux'].slug
        assert payload['input']['image_resolution'] == '1K' and payload['input']['max_images'] == 1
        return httpx.Response(200, json={'id': 'gen_flux', 'status': 'pending'})
    use_transport(monkeypatch, handler)
    job_id = '5' * 32
    assert await image.start(session, user, settings, 'кот', job_id, model_key='flux') == ('processing', None)
    job = await session.get(MediaBillingJob, job_id, populate_existing=True)
    assert job.reserved_nc == image.media_billing.rub_to_nc('1.2')


async def test_dynamic_model_revalidates_price_and_parameters_before_post(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    original = dynamic_item()
    quote = image.parse_image_catalog({'data': [original]})[0].model
    altered = dynamic_item(price='2.01')
    requests = []
    def handler(request):
        requests.append(request.method)
        return httpx.Response(200, json=altered)
    use_transport(monkeypatch, handler)
    with pytest.raises(image.ImageError):
        await image.start(session, user, settings, 'кот', '6' * 32, quoted_model=quote)
    assert requests == ['GET']
    assert await session.get(MediaBillingJob, '6' * 32) is None


def test_dynamic_model_denies_unknown_output_count_or_input_requirements():
    for param, value in [('n', {'default': 4}), ('images', {'required': True, 'min': 1}),
                         ('mask', {'required': True}), ('max_images', {'min': 2, 'max': 4})]:
        body = dynamic_item()
        body['providers'][0]['parameters'][param] = value
        assert image.parse_image_catalog({'data': [body]})[0].model is None


async def test_dynamic_model_sends_exact_quote_once(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    body = dynamic_item('vendor/model:version', '2.00')
    quote = image.parse_image_catalog({'data': [body]})[0].model
    methods = []
    def handler(request):
        methods.append(request.method)
        if request.method == 'GET':
            assert request.url.path.endswith('/models/vendor/model:version')
            return httpx.Response(200, json=body)
        payload = __import__('json').loads(request.content)
        assert payload['model'] == 'vendor/model:version'
        assert payload['input']['max_images'] == 1
        assert payload['provider']['only'] == ['testprovider']
        assert payload['provider']['allow_fallbacks'] is False
        return httpx.Response(200, json={'id': 'gen_dynamic', 'status': 'pending'})
    use_transport(monkeypatch, handler)
    job_id = '7' * 32
    assert await image.start(session, user, settings, 'кот', job_id, quoted_model=quote) == ('processing', None)
    assert methods == ['GET', 'POST']
    job = await session.get(MediaBillingJob, job_id, populate_existing=True)
    assert job.reserved_nc == image.media_billing.rub_to_nc(2)


async def test_dynamic_changed_required_fields_blocks_post(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    quote = image.parse_image_catalog({'data': [dynamic_item()]})[0].model
    changed = dynamic_item()
    changed['providers'][0]['parameters']['mask'] = {'required': True}
    methods = []
    def handler(request):
        methods.append(request.method)
        return httpx.Response(200, json=changed)
    use_transport(monkeypatch, handler)
    with pytest.raises(image.ImageError):
        await image.start(session, user, settings, 'кот', '8' * 32, quoted_model=quote)
    assert methods == ['GET']


def test_catalog_rejects_truncation_or_ambiguous_ids():
    with pytest.raises(image.ImageError):
        image.parse_image_catalog({'data': [dynamic_item()] * 1501})
    with pytest.raises(image.ImageError):
        image.parse_image_catalog({'data': [dynamic_item(), dynamic_item()]})


def test_starting_price_does_not_hide_extra_charges():
    item = dynamic_item()
    item['providers'][0]['pricing']['prompt_per_million'] = '1'
    entry = image.parse_image_catalog({'data': [item]})[0]
    assert entry.starting_rub is None and entry.model is None


async def test_preflight_http_error_is_reported_without_post(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    requests = []
    def handler(request):
        requests.append(request.method)
        return httpx.Response(401, json={'error': 'private details must not be exposed'})
    use_transport(monkeypatch, handler)
    with pytest.raises(image.ImageError) as exc:
        await image.start(session, user, settings, 'кот', '9' * 32, model_key='z')
    assert 'HTTP 401' in str(exc.value) and 'не отправлена' in str(exc.value)
    assert 'private details' not in str(exc.value)
    assert requests == ['GET'] and await session.get(MediaBillingJob, '9' * 32) is None


async def test_post_http_error_is_not_retried_and_reports_safe_code(session, user_factory, settings, monkeypatch):
    from unittest.mock import AsyncMock
    user = await prepare(session, user_factory, settings)
    methods = []
    def handler(request):
        methods.append(request.method)
        if request.method == 'GET':
            return httpx.Response(200, json=z_catalog())
        return httpx.Response(402, json={'error': 'private details must not be exposed'})
    use_transport(monkeypatch, handler)
    event = AsyncMock()
    status, _ = await image.start(session, user, settings, 'кот', 'a' * 32, model_key='z', on_event=event)
    assert status == 'review' and methods == ['GET', 'POST']
    assert [call.args for call in event.await_args_list] == [('dispatching', None), ('http_error', 402)]
    job = await session.get(MediaBillingJob, 'a' * 32, populate_existing=True)
    assert job.status == 'review'


async def test_insufficient_credits_does_not_send_post_or_consume_quota(session, user_factory, settings, monkeypatch):
    user = await prepare(session, user_factory, settings)
    user.credits = Decimal('1')
    user_id = user.telegram_id
    await session.commit()
    methods = []
    def handler(request):
        methods.append(request.method)
        return httpx.Response(200, json=z_catalog())
    use_transport(monkeypatch, handler)
    with pytest.raises(image.ImageError, match='Недостаточно NC'):
        await image.start(session, user, settings, 'кот', 'b' * 32, model_key='z')
    assert methods == ['GET']
    assert await session.get(MediaBillingJob, 'b' * 32) is None
    from app.database.models import LimitPeriod
    period = (await session.execute(select(LimitPeriod).where(LimitPeriod.user_id == user_id))).scalar_one_or_none()
    assert period is None or period.image_gen_used == 0
