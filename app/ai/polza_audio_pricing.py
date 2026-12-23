"""Безопасное чтение объявленных тарифов аудио Polza, без отправки запросов к модели.

Это не расчёт окончательной стоимости: перед платным вызовом ещё необходимы
ограничение и учёт расхода, сверка фактического usage и обработка ошибок.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.ai.polza_catalog import CatalogError, _nonzero
from app.services.audio_model_check import declares_audio_input


@dataclass(frozen=True)
class AudioRates:
    prompt: Decimal
    audio: Decimal
    completion: Decimal
    context: int


def _rate(value: object) -> Decimal:
    try:
        value = Decimal(str(value))
        if not value.is_finite() or not Decimal('0.001') <= value <= Decimal('1000000'):
            raise ValueError
        return value
    except (ValueError, TypeError, InvalidOperation):
        raise CatalogError('Неизвестна цена аудио или текста') from None


def _provider_rates(provider: object) -> AudioRates:
    if not isinstance(provider, dict) or not isinstance(provider.get('pricing'), dict):
        raise CatalogError('Нет цены провайдера')
    p = provider['pricing']
    if p.get('currency') != 'RUB':
        raise CatalogError('Неизвестная валюта')
    prompt, audio, completion = (_rate(p.get(key)) for key in
                                  ('prompt_per_million', 'audio_per_million', 'completion_per_million'))
    for key in ('input_cache_read_per_million', 'input_cache_write_per_million', 'input_audio_cache_per_million'):
        if _nonzero(p.get(key)):
            try:
                value = Decimal(str(p[key]))
                ceiling = audio if key == 'input_audio_cache_per_million' else prompt
                if not value.is_finite() or value < 0 or value > ceiling:
                    raise CatalogError('Неизвестная тарификация кэша')
            except (ValueError, InvalidOperation):
                raise CatalogError('Неизвестная тарификация кэша') from None
    handled = {'currency', 'prompt_per_million', 'audio_per_million', 'completion_per_million',
               'input_cache_read_per_million', 'input_cache_write_per_million', 'input_audio_cache_per_million'}
    # Политика fail-closed: неизвестные/условные ненулевые сборы не считаем нулём.
    if any(_nonzero(value) for key, value in p.items() if key not in handled):
        raise CatalogError('Есть дополнительные или неизвестные тарифы')
    context = provider.get('context_length')
    if not isinstance(context, int) or isinstance(context, bool) or not 0 < context <= 100_000_000:
        raise CatalogError('Неизвестен лимит контекста')
    return AudioRates(prompt, audio, completion, context)


def parse_declared_audio_rates(item: object) -> AudioRates:
    if not declares_audio_input(item):
        raise CatalogError('Аудиовход не заявлен')
    providers = item.get('providers')
    if not isinstance(providers, list) or not providers:
        raise CatalogError('Нет полного списка провайдеров')
    candidates = [_provider_rates(item.get('top_provider'))]
    candidates.extend(_provider_rates(provider) for provider in providers)
    return AudioRates(max(rate.prompt for rate in candidates),
                      max(rate.audio for rate in candidates),
                      max(rate.completion for rate in candidates),
                      min(rate.context for rate in candidates))
