from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from app.services import display_currency as c


XML = b'''<ValCurs Date="20.12.2026"><Valute><CharCode>USD</CharCode><Nominal>1</Nominal><Value>90,00</Value></Valute><Valute><CharCode>KZT</CharCode><Nominal>100</Nominal><Value>18,00</Value></Valute></ValCurs>'''


def test_cbr_nominal_and_staleness():
    assert c.parse_cbr(XML, date(2026, 12, 20)) == {'USD': Decimal('90'), 'KZT': Decimal('.18')}
    with pytest.raises(c.RatesUnavailable):
        c.parse_cbr(XML, date(2026, 12, 29))
    with pytest.raises(c.RatesUnavailable):
        c.parse_cbr(b'<!DOCTYPE a><a/>')


async def test_promo_conversions_and_limits(monkeypatch):
    monkeypatch.setattr(c, 'get_rates', AsyncMock(return_value={'USD': Decimal('90'), 'KZT': Decimal('.18')}))
    assert await c.to_nc(Decimal('1'), 'STAR') == 3000
    assert await c.to_nc(Decimal('1.4932'), 'RUB') == 3000
    assert await c.to_nc(Decimal('1'), 'USD') == 180820
    assert await c.to_nc(Decimal('0'), 'KZT') == 0
    with pytest.raises(ValueError):
        await c.to_nc(Decimal('NaN'), 'NC')
    with pytest.raises(ValueError):
        await c.to_nc(Decimal('0.2'), 'NC')


async def test_balance_preferences_and_rounding(session, user_factory, monkeypatch):
    from app.services.settings_service import set_value
    user = await user_factory(user_id=83999, credits='3000')
    monkeypatch.setattr(c, 'get_rates', AsyncMock(return_value={'USD': Decimal('1'), 'KZT': Decimal('.1')}))
    await set_value(session, f'display_currency:{user.telegram_id}', 'RUB')
    assert await c.format_balance(session, user.telegram_id, user.credits) == '≈ 1.49 ₽ (3000 NC)'
    await set_value(session, f'display_currency:{user.telegram_id}', 'KZT')
    assert await c.format_balance(session, user.telegram_id, user.credits) == '≈ 15 ₸ (3000 NC)'
    monkeypatch.setattr(c, 'get_rates', AsyncMock(side_effect=c.RatesUnavailable()))
    assert 'курс временно недоступен' in await c.format_balance(session, user.telegram_id, user.credits)


async def test_promo_credit_amount_is_recalculated_and_fixed_at_creation(session, user_factory, settings, monkeypatch):
    from types import SimpleNamespace
    from sqlalchemy import select
    from app.admin.promos import on_promo_uses
    from app.database.models import PromoCode
    admin = await user_factory(user_id=settings.owner_id)
    data = {'code': 'CURRENCYTEST', 'plan': 'premium', 'duration_hours': 24,
            'promo_amount': '1', 'promo_currency': 'USD'}
    state = SimpleNamespace(get_data=AsyncMock(return_value=data), clear=AsyncMock())
    msg = SimpleNamespace(text='2', answer=AsyncMock())
    rates = {'USD': Decimal('90'), 'KZT': Decimal('.18')}
    monkeypatch.setattr(c, 'get_rates', AsyncMock(return_value=rates))
    await on_promo_uses(msg, session, admin, settings, state)
    promo = (await session.execute(select(PromoCode).where(PromoCode.code == 'CURRENCYTEST'))).scalar_one()
    assert promo.credits == 180820
    rates['USD'] = Decimal('100')
    await session.refresh(promo)
    assert promo.credits == 180820


async def test_spending_uses_selected_currency_and_keeps_exact_nc(session, user_factory, monkeypatch):
    from app.services.settings_service import set_value
    user = await user_factory(user_id=83997, credits='3000')
    monkeypatch.setattr(c, 'get_rates', AsyncMock(return_value={'USD': Decimal('90'), 'KZT': Decimal('.18')}))
    for code, expected in [('RUB', '≈ −1.49 ₽ (−3000 NC)'),
                           ('USD', '≈ −0.02 $ (−3000 NC)'),
                           ('KZT', '≈ −8 ₸ (−3000 NC)'),
                           ('STAR', '≈ −1.00 ⭐ (−3000 NC)'),
                           ('NC', '−3000 NC')]:
        await set_value(session, f'display_currency:{user.telegram_id}', code)
        assert await c.format_charge(session, user.telegram_id, user.credits) == expected
    await set_value(session, f'display_currency:{user.telegram_id}', 'USD')
    monkeypatch.setattr(c, 'get_rates', AsyncMock(side_effect=c.RatesUnavailable()))
    assert await c.format_charge(session, user.telegram_id, user.credits) == '−3000 NC (курс временно недоступен)'


async def test_private_chat_charge_uses_preference(session, user_factory):
    from types import SimpleNamespace
    from app.handlers.chat import _send_ai_answer
    from app.services.chat_service import ChatOutcome
    from app.services.settings_service import set_value
    user = await user_factory(user_id=83998)
    await set_value(session, f'display_currency:{user.telegram_id}', 'STAR')
    msg = SimpleNamespace(answer=AsyncMock())
    await _send_ai_answer(msg, ChatOutcome(ok=True, text='ответ', credits_spent=Decimal('3000')), user, session)
    assert '≈ −1.00 ⭐ (−3000 NC)' in msg.answer.await_args.args[0]


async def test_rate_fallback_message_uses_interface_language(session, user_factory, monkeypatch):
    from app.services.settings_service import set_value
    user = await user_factory(user_id=83996, credits='3000')
    await set_value(session, f'display_currency:{user.telegram_id}', 'USD')
    monkeypatch.setattr(c, 'get_rates', AsyncMock(side_effect=c.RatesUnavailable()))
    await set_value(session, f'interface_language:{user.telegram_id}', 'en')
    assert 'exchange rate temporarily unavailable' in await c.format_balance(session, user.telegram_id, user.credits)
    await set_value(session, f'interface_language:{user.telegram_id}', 'kk')
    assert 'валюта бағамы уақытша қолжетімсіз' in await c.format_balance(session, user.telegram_id, user.credits)
