"""Только чтение заявленных тарифов, без сетевых запросов и списаний."""
from decimal import Decimal

import pytest

from app.ai.polza_audio_pricing import parse_declared_audio_rates
from app.ai.polza_catalog import CatalogError


def provider(audio='30', prompt='15', output='90', **extra):
    p = {'currency': 'RUB', 'prompt_per_million': prompt, 'audio_per_million': audio,
         'completion_per_million': output, **extra}
    return {'pricing': p, 'context_length': 40000}


def item(top=None, providers=None):
    return {'type': 'chat', 'architecture': {'input_modalities': ['audio', 'text'], 'output_modalities': ['text']},
            'top_provider': top or provider(), 'providers': providers if providers is not None else [provider()]}


def test_catalog_rates_upper_bound_all_possible_providers():
    value = item(providers=[provider(audio='70', prompt='20', output='180')])
    value['providers'][0]['context_length'] = 20000
    result = parse_declared_audio_rates(value)
    assert result.audio == Decimal('70')
    assert result.prompt == Decimal('20')
    assert result.completion == Decimal('180')
    assert result.context == 20000


@pytest.mark.parametrize('changed', [
    {'audio': None}, {'audio': 0}, {'audio': 'NaN'}, {'prompt': 'Infinity'},
    {'per_request': '1'}, {'tiers': [{'cost_rub': '1'}]},
    {'internal_reasoning_per_million': '5'}, {'unknown_extra': '1'},
    {'input_audio_cache_per_million': '31'}, {'input_cache_write_per_million': '16'},
])
def test_missing_or_unbounded_rates_are_not_claimed_checked(changed):
    with pytest.raises(CatalogError):
        parse_declared_audio_rates(item(providers=[provider(**changed)]))


def test_full_provider_list_and_context_are_required():
    with pytest.raises(CatalogError):
        parse_declared_audio_rates(item(providers=[]))
    incomplete = provider()
    del incomplete['context_length']
    with pytest.raises(CatalogError):
        parse_declared_audio_rates(item(providers=[incomplete]))


def test_allowed_zero_or_empty_extras_and_bounded_cache():
    p = provider(input_audio_cache_per_million='3', input_cache_read_per_million='2',
                 input_cache_write_per_million='0', per_request={}, overrides=[])
    assert parse_declared_audio_rates(item(top=p, providers=[p])).audio == 30
