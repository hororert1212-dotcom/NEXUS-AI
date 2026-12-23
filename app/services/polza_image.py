"""Экспериментальная генерация одного изображения Polza для владельца.

Нет повторной отправки POST. Неизвестные результаты и расходы удерживают резерв.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select

from app.ai import registry
from app.database.models import MediaBillingJob, Provider
from app.services import credits, limits, media_billing

@dataclass(frozen=True)
class ImageModel:
    slug: str
    label: str
    provider: str
    max_rub: Decimal
    image_resolution: str | None = None
    tiered: bool = False
    dynamic: bool = False


# Консервативные верхние пределы тарифа: при повышении цены запрос блокируется.
# Тарифы проверены в каталоге Polza, но работоспособность не проверена платным запросом.
MODELS = {
    'flux': ImageModel('black-forest-labs/flux-3-image-klein', 'FLUX 3 Image Klein', 'mie', Decimal('1.20'), '1K', tiered=True),
    'z': ImageModel('tongyi-mai/z-image', 'Z-Image', 'mie', Decimal('1.40')),
    'seed': ImageModel('bytedance/seedream-4', 'Seedream 4', 'mie', Decimal('3'), '1K'),
}
DEFAULT_MODEL = 'flux'
MAX_RESPONSE_BYTES = 8_000_000
BASE = 'https://polza.ai/api/v1'


class ImageError(Exception):
    pass


def validate_catalog(body, model: ImageModel):
    """Только известный фиксированный тариф без дополнительных полей."""
    if isinstance(body, dict) and body.get('id') == model.slug:
        items = [body]
    else:
        items = body.get('data') if isinstance(body, dict) else None
    if not isinstance(items, list):
        raise ImageError('Каталог недоступен.')
    entries = [item for item in items if isinstance(item, dict) and item.get('id') == model.slug]
    if len(entries) != 1 or entries[0].get('type') != 'image':
        raise ImageError('Модель отсутствует в каталоге.')
    providers = entries[0].get('providers')
    if not isinstance(providers, list):
        raise ImageError('Каталог не вернул список провайдеров.')
    matches = [p for p in providers if isinstance(p, dict) and isinstance(p.get('name'), str) and p['name'].lower() == model.provider]
    if len(matches) != 1:
        raise ImageError('Поставщик модели недоступен.')
    p = matches[0].get('pricing')
    if not isinstance(p, dict) or p.get('currency') != 'RUB':
        raise ImageError('Тариф не подтверждён.')
    if model.tiered:
        # Единственная разрешённая сетка: одна картинка, разрешение 1K.
        # Неизвестные условия или дополнительные сборы требуют пересмотра кода.
        if set(p) != {'currency', 'tiers', 'unitParam'} or p['unitParam'] != 'max_images':
            raise ImageError('Неизвестная тарификация модели.')
        tiers = p['tiers']
        if not isinstance(tiers, list) or len(tiers) != 4:
            raise ImageError('Неизвестная тарифная сетка.')
        found = {}
        for tier in tiers:
            if not isinstance(tier, dict) or set(tier) != {'conditions', 'cost_rub'}:
                raise ImageError('Неизвестная тарифная сетка.')
            conditions = tier['conditions']
            if not isinstance(conditions, list) or len(conditions) > 1:
                raise ImageError('Неизвестные условия тарифа.')
            condition = conditions[0] if conditions else ''
            if condition not in ('', 'image_resolution=1K', 'image_resolution=2K', 'image_resolution=4K') or condition in found:
                raise ImageError('Неизвестные условия тарифа.')
            try:
                amount = Decimal(str(tier['cost_rub']))
                if not amount.is_finite() or amount <= 0:
                    raise ValueError
            except (InvalidOperation, ValueError, TypeError):
                raise ImageError('Некорректный тариф.') from None
            found[condition] = amount
        if set(found) != {'', 'image_resolution=1K', 'image_resolution=2K', 'image_resolution=4K'}:
            raise ImageError('Неполная тарифная сетка.')
        price = found['image_resolution=1K']
    else:
        if any(v not in (None, '', 0, '0', '0.00', [], {}) for k, v in p.items() if k not in ('currency', 'per_request')):
            raise ImageError('Обнаружена дополнительная тарификация.')
        try:
            price = Decimal(str(p.get('per_request')))
        except (InvalidOperation, ValueError, TypeError):
            raise ImageError('Цена отсутствует.') from None
    if not price.is_finite() or not Decimal('0') < price <= model.max_rub:
        raise ImageError('Цена отсутствует или выше лимита.')
    if model.dynamic and not _supports_simple_request(entries[0], matches[0]):
        raise ImageError('Параметры модели изменились.')
    return price



@dataclass(frozen=True)
class CatalogEntry:
    slug: str
    label: str
    starting_rub: Decimal | None
    conditional: bool
    model: ImageModel | None


def _supports_simple_request(item, provider):
    """Не угадываем обязательные поля и количество создаваемых картинок."""
    endpoints = item.get('endpoints')
    if not isinstance(endpoints, list) or '/api/v1/media' not in endpoints:
        return False
    params = provider.get('parameters')
    if not isinstance(params, dict) or any(not isinstance(v, dict) for v in params.values()):
        return False
    prompt, aspect, count = (params.get(k) for k in ('prompt', 'aspect_ratio', 'max_images'))
    if not all(isinstance(v, dict) for v in (prompt, aspect, count)):
        return False
    values = aspect.get('values')
    if values is None:
        if aspect.get('default') != '1:1':
            return False
    elif not isinstance(values, list) or '1:1' not in values:
        return False
    try:
        if any(isinstance(count.get(k), bool) for k in ('min', 'max')):
            return False
        if not Decimal(str(count.get('min'))) <= 1 <= Decimal(str(count.get('max'))):
            return False
        max_length = prompt.get('max_length')
        if max_length is not None and (isinstance(max_length, bool) or int(max_length) < 1000):
            return False
    except (ValueError, TypeError, InvalidOperation):
        return False
    if any(key in params for key in ('n', 'num_images', 'num_outputs', 'batch_size', 'number_of_images', 'series_amount')):
        return False
    images = params.get('images')
    if isinstance(images, dict) and (images.get('required') is True or images.get('min', 0) not in (0, None)):
        return False
    if any(isinstance(v, dict) and v.get('required') is True and k not in {'prompt', 'aspect_ratio', 'max_images'}
           for k, v in params.items()):
        return False
    return True


def _starting_price(pricing):
    """Нижняя цена каталога для сортировки, не расчёт стоимости запроса."""
    if not isinstance(pricing, dict) or pricing.get('currency') != 'RUB':
        return None
    if any(v not in (None, '', 0, '0', '0.00', [], {}) for k, v in pricing.items()
           if k not in {'currency', 'per_request', 'tiers', 'unitParam'}):
        return None
    if pricing.get('unitParam') not in (None, 'max_images'):
        return None
    if pricing.get('per_request') is not None and pricing.get('tiers'):
        return None
    values = []
    if pricing.get('per_request') is not None:
        values = [pricing['per_request']]
    elif isinstance(pricing.get('tiers'), list) and pricing['tiers']:
        tiers = pricing['tiers']
        if any(not isinstance(t, dict) or 'cost_rub' not in t or 'conditions' not in t for t in tiers):
            return None
        values = [t['cost_rub'] for t in tiers]
    try:
        amounts = [Decimal(str(v)) for v in values if not isinstance(v, bool)]
        if len(amounts) != len(values) or not amounts or any(not v.is_finite() or v <= 0 or v > 100000 for v in amounts):
            return None
        return min(amounts)
    except (InvalidOperation, ValueError, TypeError):
        return None


def parse_image_catalog(body):
    """Весь полученный каталог; неизвестные цены идут в конце, запуски fail-closed."""
    data = body.get('data') if isinstance(body, dict) else None
    if not isinstance(data, list) or len(data) > 1500:
        raise ImageError('Каталог изображений имеет неподдерживаемый размер или формат.')
    entries, seen = [], set()
    for raw in data:
        if not isinstance(raw, dict) or raw.get('type') != 'image':
            continue
        slug = raw.get('id')
        if (not isinstance(slug, str) or not re.fullmatch(r'[A-Za-z0-9._/:-]{1,120}', slug)
                or '..' in slug or slug.startswith('/') or slug.endswith('/') or slug in seen):
            raise ImageError('Каталог содержит некорректные или повторяющиеся ID.')
        seen.add(slug)
        name = raw.get('name')
        label = re.sub(r'[\x00-\x1f\x7f]', '', name).strip()[:100] if isinstance(name, str) else ''
        label = label or slug
        providers = raw.get('providers')
        if not isinstance(providers, list):
            providers = []
        amounts = [_starting_price(p.get('pricing')) for p in providers if isinstance(p, dict)]
        amounts = [v for v in amounts if v is not None]
        minimum = min(amounts) if amounts else None
        selectable = None
        for model in MODELS.values():
            if model.slug == slug:
                try:
                    validate_catalog(raw, model)
                    selectable = model
                except ImageError:
                    pass
                break
        # Другие модели подключаются только при фиксированной цене и явно
        # описанных параметрах одного изображения, без обязательных вложений.
        if selectable is None and slug not in {m.slug for m in MODELS.values()}:
            candidates = []
            for provider in providers:
                if not isinstance(provider, dict):
                    continue
                name = provider.get('name')
                if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,50}', name):
                    continue
                price = _starting_price(provider.get('pricing'))
                if price is None or price > 100 or not _supports_simple_request(raw, provider):
                    continue
                candidate = ImageModel(slug, label, name.lower(), price, dynamic=True)
                try:
                    validate_catalog(raw, candidate)
                except ImageError:
                    continue
                candidates.append(candidate)
            if candidates:
                selectable = min(candidates, key=lambda x: (x.max_rub, x.provider))
        conditional = minimum is not None and any(isinstance(p, dict) and isinstance(p.get('pricing'), dict)
                            and bool(p['pricing'].get('tiers')) and _starting_price(p['pricing']) == minimum for p in providers)
        entries.append(CatalogEntry(slug, label, minimum, conditional, selectable))
    return sorted(entries, key=lambda e: (e.starting_rub is None, e.starting_rub or Decimal(0), e.label.casefold(), e.slug))


async def fetch_image_catalog(session, settings):
    key = await get_key(session, settings)
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
            body = await _json(client, 'GET', BASE + '/models',
                params={'type': 'image', 'include_providers': 'true'}, headers={'Authorization': 'Bearer ' + key})
        return parse_image_catalog(body)
    except (httpx.HTTPError, ImageError):
        raise ImageError('Не удалось загрузить полный каталог изображений Polza.') from None

def output_url(body):
    data = body.get('data') if isinstance(body, dict) else None
    if isinstance(data, list):
        data = data[0] if data else None
    if not isinstance(data, dict):
        return None
    url = data.get('url')
    if not isinstance(url, str) or len(url) > 2048:
        return None
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or '').lower()
        if (parsed.scheme != 'https' or not host.endswith('.polza.ai') or
                parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443)):
            return None
    except ValueError:
        return None
    return url


def usage_cost(body):
    usage = body.get('usage') if isinstance(body, dict) else None
    if not isinstance(usage, dict) or 'cost_rub' not in usage or isinstance(usage['cost_rub'], bool):
        return None
    try:
        value = Decimal(str(usage['cost_rub']))
        if not value.is_finite() or value < 0 or value > Decimal('1000000'):
            return None
        return value
    except (InvalidOperation, ValueError, TypeError):
        return None


async def _json(client, method, url, **kwargs):
    async with client.stream(method, url, **kwargs) as response:
        response.raise_for_status()
        content = bytearray()
        async for chunk in response.aiter_bytes():
            content.extend(chunk)
            if len(content) > MAX_RESPONSE_BYTES:
                raise ImageError('Слишком большой ответ провайдера.')
        import json
        try:
            body = json.loads(content)
        except (ValueError, UnicodeDecodeError):
            raise ImageError('Неизвестный ответ провайдера.') from None
        if not isinstance(body, dict):
            raise ImageError('Неизвестный ответ провайдера.')
        return body


async def get_key(session, settings):
    provider = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one_or_none()
    if not provider or not provider.enabled:
        raise ImageError('Провайдер Polza отключён или не найден.')
    try:
        parsed = urlsplit(provider.base_url)
        if (parsed.scheme != 'https' or parsed.hostname != 'polza.ai' or parsed.port not in (None, 443)
                or parsed.username or parsed.password):
            raise ValueError
    except ValueError:
        raise ImageError('Небезопасный адрес Polza.') from None
    key = registry.resolve_key(provider, settings)
    if not key:
        raise ImageError('Ключ Polza не настроен.')
    return key


async def _notify_event(callback, event, detail):
    """Уведомление не должно ломать учёт и вызывать повтор платного POST."""
    if callback is None:
        return
    import asyncio
    try:
        await asyncio.wait_for(callback(event, detail), timeout=3)
    except Exception:
        pass


async def start(session, user, settings, prompt, job_id, model_key=DEFAULT_MODEL, quoted_model=None, on_event=None):
    """Возвращает (статус, URL); все ошибки после отправки требуют сверки."""
    model = quoted_model if isinstance(quoted_model, ImageModel) else MODELS.get(model_key) if isinstance(model_key, str) else None
    if model is None:
        raise ImageError('Модель недоступна.')
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 1000:
        raise ImageError('Описание должно содержать от 1 до 1000 символов.')
    key = await get_key(session, settings)
    headers = {'Authorization': 'Bearer ' + key}
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
        try:
            catalog = await _json(client, 'GET', BASE + '/models/' + model.slug, headers=headers)
            validate_catalog(catalog, model)
        except httpx.TimeoutException:
            raise ImageError('Polza не ответила на проверку цены. Генерация не отправлена; NC не списаны.') from None
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code in (401, 403):
                reason = 'Polza отклонила доступ к каталогу (HTTP ' + str(code) + '). Проверьте подключение и права ключа в админ-панели.'
            elif code == 429:
                reason = 'Polza ограничила частоту проверки каталога (HTTP 429).'
            else:
                reason = 'Каталог Polza ответил HTTP ' + str(code) + '.'
            raise ImageError(reason + ' Генерация не отправлена; NC не списаны.') from None
        except httpx.HTTPError:
            raise ImageError('Не удалось соединиться с каталогом Polza. Генерация не отправлена; NC не списаны.') from None
        except ImageError as exc:
            raise ImageError('Не удалось подтвердить тариф: ' + str(exc) + ' Генерация не отправлена; NC не списаны.') from None
        try:
            await limits.reserve(session, user.telegram_id, limits.effective_plan(user, settings).value, 'image_gen')
            created = await media_billing.reserve(session, job_id=job_id, user_id=user.telegram_id, kind='image', amount=media_billing.rub_to_nc(model.max_rub))
            if not created:
                await session.rollback()
                raise ImageError('Задание с таким идентификатором уже существует.')
            if not await media_billing.mark_dispatching(session, job_id):
                await session.rollback()
                raise ImageError('Запрос уже был запущен.')
            await session.commit()
        except limits.LimitExceeded:
            await session.rollback()
            raise ImageError('Лимит генерации изображений исчерпан или недоступен по тарифу. Генерация не отправлена; NC не списаны.') from None
        except credits.InsufficientCredits:
            await session.rollback()
            raise ImageError('Недостаточно NC для резерва. Проверьте баланс в профиле. Генерация не отправлена; NC не списаны.') from None
        # С этого момента второй POST не выполняется даже при таймауте/перезапуске.
        await _notify_event(on_event, 'dispatching', None)
        try:
            inputs = {'prompt': prompt.strip(), 'aspect_ratio': '1:1', 'max_images': 1}
            if model.image_resolution is not None:
                inputs['image_resolution'] = model.image_resolution
            body = await _json(client, 'POST', BASE + '/media', headers=headers, json={
                'model': model.slug, 'input': inputs,
                'async': True, 'provider': {'only': [model.provider], 'allow_fallbacks': False, 'max_price': {'request': float(model.max_rub)}},
            })
            provider_id = body.get('id')
            if not isinstance(provider_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', provider_id):
                raise ImageError('Не получен идентификатор задания.')
            if not await media_billing.mark_processing(session, job_id, provider_id):
                raise ImageError('Не удалось сохранить идентификатор задания.')
            await session.commit()
            return await process_response(session, job_id, body)
        except (httpx.HTTPError, ImageError, ValueError) as exc:
            if isinstance(exc, httpx.HTTPStatusError):
                await _notify_event(on_event, 'http_error', exc.response.status_code)
            elif isinstance(exc, httpx.TimeoutException):
                await _notify_event(on_event, 'timeout', None)
            else:
                await _notify_event(on_event, 'unknown', None)
            await session.rollback()
            await media_billing.mark_review(session, job_id)
            await session.commit()
            return 'review', None


async def process_response(session, job_id, body):
    status = body.get('status')
    if status in ('pending', 'processing'):
        return 'processing', None
    if status not in ('completed', 'failed', 'cancelled'):
        await media_billing.mark_review(session, job_id)
        await session.commit()
        return 'review', None
    cost = usage_cost(body)
    url = output_url(body) if status == 'completed' else None
    if cost is None:
        await media_billing.mark_review(session, job_id)
        await session.commit()
        return 'review', url
    result = await media_billing.settle(session, job_id, media_billing.rub_to_nc(cost))
    await session.commit()
    if result == 'review':
        return 'review', url
    return ('completed' if status == 'completed' else 'failed'), url


async def check(session, user_id, settings, job_id):
    job = await session.get(MediaBillingJob, job_id, populate_existing=True)
    if job is None or job.user_id != user_id or job.kind != 'image':
        raise ImageError('Задание не найдено.')
    if job.status not in ('processing', 'settled', 'review') or not job.provider_id:
        return job.status, None
    prior_status = job.status
    key = await get_key(session, settings)
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
            body = await _json(client, 'GET', BASE + '/media/' + job.provider_id, headers={'Authorization': 'Bearer ' + key})
        if body.get('id') != job.provider_id:
            raise ImageError('Идентификатор ответа не совпадает.')
        if prior_status != 'processing':
            return prior_status, output_url(body) if body.get('status') == 'completed' else None
        return await process_response(session, job_id, body)
    except (httpx.HTTPError, ImageError):
        return prior_status, None
