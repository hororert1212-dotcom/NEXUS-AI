"""Получение подтверждённых тарифов текстовых моделей Polza.

Никакие ключи или ответы сервера не пишутся в журналы.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from dataclasses import dataclass

import re
import httpx
from sqlalchemy import select

from app.ai.pricing import PolzaRate
from app.database.models import AIModel
from app.services.settings_service import set_value

CATALOG_URL = "https://polza.ai/api/v1/models"
RECOMMENDED = (
    "deepseek/deepseek-v4-flash",
    "qwen/qwen4-35b-a3b",
    "google/gemini-3-flash-preview",
    "anthropic/claude-sonnet-4.6",
)


class CatalogError(Exception):
    """Каталог недоступен или не содержит безопасного тарифа."""


@dataclass(frozen=True)
class CatalogModel:
    slug: str
    name: str
    rate: PolzaRate
    context: int = 0
    max_output: int = 0


def _positive(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or not Decimal('0.001') <= result <= Decimal('1000000'):
            raise ValueError
        return result
    except (InvalidOperation, ValueError, TypeError):
        raise CatalogError('Цена неизвестна') from None


def _nonzero(value):
    if value is None or value == {} or value == [] or value == '':
        return False
    try:
        n = Decimal(str(value))
        return not n.is_finite() or n != 0
    except (InvalidOperation, ValueError):
        return True


def parse_model(item):
    """Не используем тарифы с отдельной платой за запрос/reasoning или условиями."""
    if not isinstance(item, dict) or item.get('type') != 'chat':
        raise CatalogError('Не текстовая модель')
    slug = item.get('id')
    if not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9._/:-]+", slug) or len(slug) > 120:
        raise CatalogError('Некорректный идентификатор')
    architecture = item.get('architecture')
    if not isinstance(architecture, dict) or 'text' not in (architecture.get('input_modalities') or []) or 'text' not in (architecture.get('output_modalities') or []):
        raise CatalogError('Нет подтверждённой текстовой модальности')
    provider = item.get('top_provider')
    if not isinstance(provider, dict) or not isinstance(provider.get('pricing'), dict):
        raise CatalogError('Цена неизвестна')
    p = provider['pricing']
    if p.get('currency') != 'RUB':
        raise CatalogError('Неизвестная валюта')
    # Кэш может быть дороже обычного входа: в таком случае безопасного расчёта нет.
    in_price, out_price = _positive(p.get('prompt_per_million')), _positive(p.get('completion_per_million'))
    for field in ('per_request', 'request_per_thousand', 'internal_reasoning_per_million', 'overrides', 'tiers', 'billingUnit', 'unitParam'):
        if _nonzero(p.get(field)):
            raise CatalogError('Дополнительная или условная тарификация')
    for field in ('input_cache_read_per_million', 'input_cache_write_per_million'):
        if _nonzero(p.get(field)):
            try:
                cache_price = Decimal(str(p[field]))
                if not cache_price.is_finite() or cache_price < 0 or cache_price > in_price:
                    raise CatalogError('Дополнительная тарификация кэша')
            except (InvalidOperation, ValueError):
                raise CatalogError('Неизвестная тарификация кэша') from None
    providers = item.get('providers')
    if providers is not None:
        if not isinstance(providers, list):
            raise CatalogError('Неизвестные провайдеры')
        for candidate in providers:
            if not isinstance(candidate, dict):
                raise CatalogError('Неизвестный провайдер')
            single = dict(item)
            single.pop('providers', None)
            single['top_provider'] = candidate
            other = parse_model(single).rate
            in_price = max(in_price, other.input_rub_per_million)
            out_price = max(out_price, other.output_rub_per_million)
    def limit(field):
        val = provider.get(field)
        return val if isinstance(val, int) and not isinstance(val, bool) and 0 < val < 100000000 else 0
    name = item.get('name')
    name = re.sub(r"[<>&\x00-\x1f]", "", name)[:120] if isinstance(name, str) and name else slug
    name = name or slug
    return CatalogModel(slug, name, PolzaRate(in_price, out_price), limit('context_length'), limit('max_completion_tokens'))


async def verify_key(key: str) -> None:
    """Проверяем ключ через документированный баланс без платного запроса к модели."""
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            response = await client.get('https://polza.ai/api/v2/balance', headers={'Authorization': 'Bearer ' + key})
            response.raise_for_status()
            body = response.json()
            if not isinstance(body, dict) or isinstance(body.get('amount'), bool):
                raise ValueError
            amount = Decimal(str(body.get('amount')))
            if not amount.is_finite():
                raise ValueError
    except (httpx.HTTPError, ValueError, TypeError, InvalidOperation):
        raise CatalogError('Не удалось проверить ключ') from None


async def fetch_catalog(key: str) -> dict:
    if not key:
        raise CatalogError('Ключ не задан')
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            response = await client.get(CATALOG_URL, params={'type': 'chat', 'include_providers': 'true'}, headers={'Authorization': 'Bearer ' + key})
            response.raise_for_status()
            body = response.json()
        data = body.get('data') if isinstance(body, dict) else None
        if not isinstance(data, list):
            raise CatalogError('Неверный формат каталога')
        return {item['id']: item for item in data if isinstance(item, dict) and isinstance(item.get('id'), str)}
    except (httpx.HTTPError, ValueError, TypeError):
        raise CatalogError('Не удалось получить каталог Polza. Проверьте ключ и соединение.') from None


async def sync_catalog(session, provider, catalog, updated_by):
    """Добавляем текстовые модели без неподдерживаемой тарификации.

    Идентификатор глобально уникален в текущей БД: чужую запись не меняем.
    Ручные настройки уже добавленных моделей не трогаем.
    """
    added, updated, skipped = [], [], {}
    existing_models = {m.slug: m for m in (await session.execute(select(AIModel))).scalars()}
    for slug, raw in sorted(catalog.items()):
        if slug.lower() == 'openai/gpt-6.3-astra':
            skipped[slug] = 'доступность модели не подтверждена'
            existing = existing_models.get(slug)
            if existing is not None and existing.provider_id == provider.id:
                await set_value(session, f'polza_catalog_block:{existing.id}', 'true', updated_by=updated_by)
            continue
        try:
            item = parse_model(raw)
        except CatalogError as exc:
            skipped[slug] = str(exc)
            existing = existing_models.get(slug)
            if existing is not None and existing.provider_id == provider.id:
                await set_value(session, f'polza_catalog_block:{existing.id}', 'true', updated_by=updated_by)
            continue
        existing = existing_models.get(slug)
        if existing is not None and existing.provider_id != provider.id:
            skipped[slug] = 'ID уже занят другим провайдером'
            continue
        if existing is None:
            existing = AIModel(provider_id=provider.id, slug=slug, display_name=item.name, description='Текстовая модель Polza', category='text', capabilities='text', is_free=False, allowed_plans='trial,premium,pro', context_length=item.context, max_output=item.max_output, price_in=0, price_out=0, enabled=True, status='unconfigured', priority=100, is_default=False)
            session.add(existing)
            await session.flush()
            added.append(slug)
        else:
            updated.append(slug)
        await set_value(session, f'polza_catalog_block:{existing.id}', 'false', updated_by=updated_by)
        from app.ai.model_groups import catalog_groups
        await set_value(session, f'polza_groups:{existing.id}', catalog_groups(raw), updated_by=updated_by)
        await set_value(session, f'polza_rub_in:{existing.id}', str(item.rate.input_rub_per_million), updated_by=updated_by)
        await set_value(session, f'polza_rub_out:{existing.id}', str(item.rate.output_rub_per_million), updated_by=updated_by)
    for slug in RECOMMENDED:
        if slug not in catalog:
            skipped[slug] = 'нет в каталоге Polza'
    return added, updated, skipped


def sync_summary(added, updated, skipped):
    """Ограниченная сводка помещается в сообщение Telegram даже для большого каталога."""
    from collections import Counter
    from html import escape
    reasons = Counter(skipped.values())
    summary = f"Добавлено: {len(added)}, обновлено: {len(updated)}, пропущено: {len(skipped)}."
    if reasons:
        summary += "\nПричины: " + "; ".join(f"{escape(reason)} — {count}" for reason, count in sorted(reasons.items())) + "."
    for slug in RECOMMENDED:
        if slug in skipped:
            summary += f"\n• {escape(slug)}: {escape(skipped[slug])}."
    return summary


async def fetch_popularity() -> list[str]:
    """Порядок общего каталога Polza; не мировой рейтинг моделей.

    Получаем все страницы публичного каталога, не отправляя API-ключ.
    Неполный или противоречивый ответ не заменяет предыдущую копию.
    """
    ordered: list[str] = []
    seen: set[str] = set()
    expected_pages = None
    expected_total = None
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            for page in range(1, 51):
                response = await client.get(
                    'https://polza.ai/api/v1/models/catalog',
                    params={'type': 'chat', 'sortBy': 'popular', 'sortOrder': 'desc',
                            'page': page, 'limit': 100},
                    headers={'accept-language': 'ru'},
                )
                response.raise_for_status()
                body = response.json()
                if not isinstance(body, dict):
                    raise ValueError
                data, meta = body.get('data'), body.get('meta')
                if not isinstance(data, list) or not isinstance(meta, dict):
                    raise ValueError
                total, pages, actual_page = meta.get('total'), meta.get('totalPages'), meta.get('page')
                if any(not isinstance(n, int) or isinstance(n, bool) for n in (total, pages, actual_page)):
                    raise ValueError
                if total <= 0 or not 1 <= pages <= 50 or actual_page != page:
                    raise ValueError
                if expected_pages is None:
                    expected_pages, expected_total = pages, total
                elif pages != expected_pages or total != expected_total:
                    raise ValueError
                if not data:
                    raise ValueError
                for item in data:
                    slug = item.get('id') if isinstance(item, dict) else None
                    if not isinstance(slug, str) or not slug or len(slug) > 120 or slug in seen:
                        raise ValueError
                    ordered.append(slug)
                    seen.add(slug)
                if page == expected_pages:
                    if len(ordered) != expected_total:
                        raise ValueError
                    return ordered
    except (httpx.HTTPError, ValueError, TypeError):
        raise CatalogError('Не удалось получить рейтинг популярности Polza') from None
    raise CatalogError('Не удалось получить рейтинг популярности Polza')


async def save_popularity(session, ordered: list[str], updated_by: int) -> None:
    from datetime import datetime, timezone
    await set_value(session, 'polza_popularity', {
        'ids': ordered, 'updated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }, updated_by=updated_by)


async def load_popularity(session) -> tuple[dict[str, int], str | None]:
    import json
    from app.services.settings_service import get_raw
    raw = await get_raw(session, 'polza_popularity')
    if not raw:
        return {}, None
    try:
        data = json.loads(raw)
        ids, timestamp = data['ids'], data['updated_at']
        if not isinstance(ids, list) or not ids or not isinstance(timestamp, str):
            raise ValueError
        if not all(isinstance(slug, str) and slug for slug in ids) or len(set(ids)) != len(ids):
            raise ValueError
        return {slug: rank for rank, slug in enumerate(ids)}, timestamp
    except (ValueError, TypeError, KeyError):
        return {}, None
