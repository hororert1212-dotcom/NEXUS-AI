"""Диагностика аудиовхода существующих моделей без платных запросов."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from app.ai import polza_catalog, pricing, registry
from app.services.limits import effective_plan


@dataclass(frozen=True)
class AudioModelCheck:
    names: tuple[str, ...]
    inspected: int
    reason: str = ''
    priced_names: tuple[str, ...] = ()


def declares_audio_input(item: object) -> bool:
    """Данные каталога — лишь заявление, а не подтверждение успешного запроса."""
    if not isinstance(item, dict) or item.get('type') != 'chat':
        return False
    architecture = item.get('architecture')
    if not isinstance(architecture, dict):
        return False
    inputs = architecture.get('input_modalities')
    outputs = architecture.get('output_modalities')
    return isinstance(inputs, list) and 'audio' in inputs and isinstance(outputs, list) and 'text' in outputs


async def check(session, user, settings) -> AudioModelCheck:
    """Сверяет Polza с моделями в локальном реестре и доступом данного тарифа."""
    plan = effective_plan(user, settings).value
    pairs = await registry.usable_models(session, plan, settings)
    pairs = [(model, provider) for model, provider in pairs if pricing.is_polza(provider)]
    if not pairs:
        return AudioModelCheck((), 0, 'no_models')
    provider = pairs[0][1]
    # Не приписываем сведения одному аккаунту другого провайдера из реестра.
    pairs = [(model, candidate) for model, candidate in pairs if candidate.id == provider.id]
    try:
        url = urlsplit(provider.base_url)
        if (url.scheme != 'https' or url.hostname != 'polza.ai'
                or url.port not in (None, 443) or url.username or url.password):
            return AudioModelCheck((), 0, 'unavailable')
        key = registry.resolve_key(provider, settings)
        if not key:
            return AudioModelCheck((), 0, 'unavailable')
        catalog = await polza_catalog.fetch_catalog(key)
    except (polza_catalog.CatalogError, ValueError):
        return AudioModelCheck((), 0, 'unavailable')
    from app.ai.polza_audio_pricing import parse_declared_audio_rates
    names, priced = [], []
    for model, _ in pairs:
        item = catalog.get(model.slug)
        if not declares_audio_input(item):
            continue
        names.append(model.display_name)
        try:
            parse_declared_audio_rates(item)
            priced.append(model.display_name)
        except polza_catalog.CatalogError:
            pass
    # При совпадающих названиях не приписываем цену модели с неполными данными.
    confirmed_names = [name for name in set(priced) if priced.count(name) == names.count(name)]
    return AudioModelCheck(tuple(sorted(names, key=str.casefold)), len(pairs),
                           priced_names=tuple(sorted(confirmed_names, key=str.casefold)))
