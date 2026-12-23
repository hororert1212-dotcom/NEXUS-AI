"""Рублёвые тарифы Polza не смешиваются с долларовой экономикой."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.ai.pricing import (PolzaRate, PricingConfigurationError, charge_for_model,
                            is_polza, model_credit_rate)


def test_polza_input_output_and_rounding():
    rate = PolzaRate(Decimal('5.49'), Decimal('10.99'))
    usd, nc = charge_for_model(SimpleNamespace(), 1000, 500, 200, rate, SimpleNamespace())
    assert usd == 0
    assert nc == Decimal('24.816')
    # Минимальный ненулевой расход округляется вверх, а не теряется.
    assert charge_for_model(SimpleNamespace(), 1, 0, 0, rate, SimpleNamespace())[1] == Decimal('0.013')


def test_provider_identity():
    assert is_polza(SimpleNamespace(name='polza', base_url='https://other.example'))
    assert is_polza(SimpleNamespace(name='custom', base_url='https://polza.ai/api/v1'))
    assert not is_polza(SimpleNamespace(name='other', base_url='https://polza.ai.evil.example'))


@pytest.mark.asyncio
@pytest.mark.parametrize('input_rate,output_rate', [(None, '2'), ('1', None), ('NaN', '2'), ('0', '2'), ('-1', '2'), ('1', 'Infinity')])
async def test_missing_or_invalid_prices_block(input_rate, output_rate):
    provider = SimpleNamespace(name='polza', base_url='https://polza.ai/api/v1')
    session = SimpleNamespace(get=AsyncMock(return_value=provider))
    model = SimpleNamespace(id=10, provider_id=1)
    from unittest.mock import patch
    with patch('app.services.settings_service.get_raw', new=AsyncMock(side_effect=[None, input_rate, output_rate])):
        with pytest.raises(PricingConfigurationError):
            await model_credit_rate(session, model)


@pytest.mark.asyncio
async def test_valid_prices_loaded_separately():
    provider = SimpleNamespace(name='polza', base_url='https://polza.ai/api/v1')
    session = SimpleNamespace(get=AsyncMock(return_value=provider))
    from unittest.mock import patch
    with patch('app.services.settings_service.get_raw', new=AsyncMock(side_effect=[None, '5.49', '10.99'])):
        rate = await model_credit_rate(session, SimpleNamespace(id=10, provider_id=1))
    assert rate == PolzaRate(Decimal('5.49'), Decimal('10.99'))


@pytest.mark.asyncio
async def test_unconfigured_text_and_vision_stop_before_reserve(monkeypatch):
    from app.services import chat_service
    provider = SimpleNamespace(name='polza', base_url='https://polza.ai/api/v1')
    model = SimpleNamespace(id=10, provider_id=1)
    session = SimpleNamespace(get=AsyncMock(return_value=provider))
    monkeypatch.setattr(chat_service.router, 'pick_model', AsyncMock(return_value=(model, provider, None)))
    reserve = AsyncMock()
    monkeypatch.setattr(chat_service.limits_service, 'reserve', reserve)
    monkeypatch.setattr(chat_service.limits_service, 'effective_plan', lambda *args: SimpleNamespace(value='pro'))
    user = SimpleNamespace(telegram_id=123)
    settings = SimpleNamespace()
    monkeypatch.setattr('app.services.settings_service.get_raw', AsyncMock(return_value=None))
    text = await chat_service.handle_text(session, user, settings, 'Привет')
    vision = await chat_service.handle_vision(session, user, settings, 'image', 'image/jpeg', 'Опиши')
    assert text.error_kind == vision.error_kind == 'pricing_unconfigured'
    reserve.assert_not_awaited()
