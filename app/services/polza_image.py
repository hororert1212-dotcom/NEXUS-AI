"""Экспериментальная генерация одного изображения Polza для владельца.

Нет повторной отправки POST. Неизвестные результаты и расходы удерживают резерв.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select

from app.ai import registry
from app.database.models import MediaBillingJob, Provider
from app.services import credits, limits, media_billing

MODEL = 'bytedance/seedream-4'
PROVIDER = 'mie'
MAX_COST_RUB = Decimal('3')
MAX_RESPONSE_BYTES = 8_000_000
BASE = 'https://polza.ai/api/v1'


class ImageError(Exception):
    pass


def validate_catalog(body):
    """Только известный фиксированный тариф без дополнительных полей."""
    if isinstance(body, dict) and body.get('id') == MODEL:
        items = [body]
    else:
        items = body.get('data') if isinstance(body, dict) else None
    if not isinstance(items, list):
        raise ImageError('Каталог недоступен.')
    entries = [item for item in items if isinstance(item, dict) and item.get('id') == MODEL]
    if len(entries) != 1 or entries[0].get('type') != 'image':
        raise ImageError('Модель отсутствует в каталоге.')
    providers = entries[0].get('providers')
    if not isinstance(providers, list):
        raise ImageError('Каталог не вернул список провайдеров.')
    matches = [p for p in providers if isinstance(p, dict) and isinstance(p.get('name'), str) and p['name'].lower() == PROVIDER]
    if len(matches) != 1:
        raise ImageError('Поставщик модели недоступен.')
    p = matches[0].get('pricing')
    if not isinstance(p, dict) or p.get('currency') != 'RUB':
        raise ImageError('Тариф не подтверждён.')
    if any(v not in (None, '', 0, '0', '0.00', [], {}) for k, v in p.items() if k not in ('currency', 'per_request')):
        raise ImageError('Обнаружена дополнительная тарификация.')
    try:
        price = Decimal(str(p.get('per_request')))
        if not price.is_finite() or not Decimal('0') < price <= MAX_COST_RUB:
            raise ValueError
    except (InvalidOperation, ValueError, TypeError):
        raise ImageError('Цена отсутствует или выше лимита.') from None
    return price


def output_url(body):
    data = body.get('data') if isinstance(body, dict) else None
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return None
    url = data[0].get('url')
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


async def start(session, user, settings, prompt, job_id):
    """Возвращает (статус, URL); все ошибки после отправки требуют сверки."""
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 1000:
        raise ImageError('Описание должно содержать от 1 до 1000 символов.')
    key = await get_key(session, settings)
    headers = {'Authorization': 'Bearer ' + key}
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
        try:
            catalog = await _json(client, 'GET', BASE + '/models/' + MODEL, headers=headers)
            validate_catalog(catalog)
        except (httpx.HTTPError, ImageError):
            raise ImageError('Не удалось подтвердить модель и цену в каталоге Polza. Запрос не отправлен.') from None
        try:
            await limits.reserve(session, user.telegram_id, limits.effective_plan(user, settings).value, 'image_gen')
            created = await media_billing.reserve(session, job_id=job_id, user_id=user.telegram_id, kind='image', amount=media_billing.rub_to_nc(MAX_COST_RUB))
            if not created:
                await session.rollback()
                raise ImageError('Задание с таким идентификатором уже существует.')
            if not await media_billing.mark_dispatching(session, job_id):
                await session.rollback()
                raise ImageError('Запрос уже был запущен.')
            await session.commit()
        except (limits.LimitExceeded, credits.InsufficientCredits):
            await session.rollback()
            raise ImageError('Недостаточно NC или исчерпан лимит генерации изображений.') from None
        # С этого момента второй POST не выполняется даже при таймауте/перезапуске.
        try:
            body = await _json(client, 'POST', BASE + '/media', headers=headers, json={
                'model': MODEL, 'input': {'prompt': prompt.strip(), 'aspect_ratio': '1:1', 'image_resolution': '1K', 'max_images': 1},
                'async': True, 'provider': {'only': [PROVIDER], 'allow_fallbacks': False, 'max_price': {'request': float(MAX_COST_RUB)}},
            })
            provider_id = body.get('id')
            if not isinstance(provider_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', provider_id):
                raise ImageError('Не получен идентификатор задания.')
            if not await media_billing.mark_processing(session, job_id, provider_id):
                raise ImageError('Не удалось сохранить идентификатор задания.')
            await session.commit()
            return await process_response(session, job_id, body)
        except (httpx.HTTPError, ImageError, ValueError):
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
