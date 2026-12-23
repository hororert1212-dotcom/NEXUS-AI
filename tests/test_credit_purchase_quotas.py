"""Тесты пополнения, квот и отключения оплаты без реальных платежей."""
import asyncio
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select

from app.database.models import RequestQuota, RequestStat, Payment
from app.services import payments, request_quotas, settings_service


async def test_credit_invoice_and_precheckout(session, user_factory, settings):
    user = await user_factory(user_id=31401)
    await settings_service.set_value(session, "payments_enabled", True)
    invoice = payments.build_credit_invoice(user.telegram_id, 1)
    assert invoice["currency"] == "XTR"
    assert invoice["payload"] == f"nc:{user.telegram_id}:1:3000"
    assert "3000 NC" in invoice["description"]
    query = SimpleNamespace(invoice_payload=invoice["payload"], total_amount=1, currency="XTR")
    await payments.validate_precheckout(session, user, query, settings)
    query.total_amount = 2
    with pytest.raises(payments.PaymentError):
        await payments.validate_precheckout(session, user, query, settings)
    with pytest.raises(payments.PaymentError):
        payments.build_credit_invoice(user.telegram_id, 0)


async def test_credit_payment_once(session, user_factory, settings):
    user = await user_factory(user_id=31402)
    event = SimpleNamespace(invoice_payload="nc:31402:1:3000", total_amount=1, currency="XTR", telegram_payment_charge_id="nc-charge")
    result = await payments.process_successful_payment(session, user, event, settings)
    assert result.status == "activated" and user.credits == Decimal(3000)
    result = await payments.process_successful_payment(session, user, event, settings)
    assert result.status == "duplicate" and user.credits == Decimal(3000)
    assert len((await session.execute(select(Payment))).scalars().all()) == 1


async def test_credit_checkout_disabled(session, user_factory, settings):
    user = await user_factory(user_id=31403)
    await settings_service.set_value(session, "payments_enabled", False)
    query = SimpleNamespace(invoice_payload="nc:31403:1:1000", total_amount=1, currency="XTR")
    with pytest.raises(payments.PaymentError, match="отключены"):
        await payments.validate_precheckout(session, user, query, settings)


async def test_quotas_independent_and_reset(session):
    await settings_service.set_value(session, "request_limit:api:1", 2)
    await settings_service.set_value(session, "request_limit:user:55", 1)
    await session.commit()
    await request_quotas.reserve(session, 1, 55)
    await session.commit()
    with pytest.raises(request_quotas.QuotaExceeded):
        await request_quotas.reserve(session, 1, 55)
    await session.commit()
    await session.refresh(await session.get(RequestQuota, "api:1"))
    assert (await session.get(RequestQuota, "api:1")).used == 1
    await request_quotas.reserve(session, 1, 56)
    await session.commit()
    with pytest.raises(request_quotas.QuotaExceeded):
        await request_quotas.reserve(session, 1, 57)
    api = await session.get(RequestQuota, "api:1")
    api.period_end = datetime.utcnow() - timedelta(seconds=1)
    await session.commit()
    await request_quotas.reserve(session, 1, 57)
    await session.commit()


async def test_api_limit_applies_to_owner(session):
    await settings_service.set_value(session, "request_limit:api:1", 0)
    with pytest.raises(request_quotas.QuotaExceeded):
        await request_quotas.reserve(session, 1, 42, owner=True)


async def test_explicit_payment_toggle(session, user_factory, settings):
    from app.admin.settings import cb_set_payments
    user = await user_factory(user_id=settings.owner_id)
    await settings_service.set_value(session, "payments_enabled", True)
    await session.commit()
    cb = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    await cb_set_payments(cb, session, user, settings)
    assert await settings_service.payments_enabled(session) is False


def test_promo_on_main_menu(settings):
    from app.keyboards.main_menu import main_menu
    kb = main_menu(SimpleNamespace(telegram_id=999, role="user"), settings)
    assert "s:promo" in [b.callback_data for row in kb.inline_keyboard for b in row]


async def test_rate_change_rejects_old_invoice(session, user_factory, settings):
    user = await user_factory(user_id=31406)
    await settings_service.set_value(session, "payments_enabled", True)
    await settings_service.set_value(session, "nc_per_star", 500)
    q = SimpleNamespace(invoice_payload="nc:31406:1:1000", total_amount=1, currency="XTR")
    with pytest.raises(payments.PaymentError, match="Курс изменился"):
        await payments.validate_precheckout(session, user, q, settings)


async def test_concurrent_api_quota(db, settings):
    from app.database.session import create_session
    async with create_session() as session:
        await settings_service.set_value(session, "request_limit:api:333", 1)
        await session.commit()
    async def attempt(uid):
        async with create_session() as s:
            try:
                await request_quotas.reserve(s, 333, uid)
                await s.commit()
                return True
            except request_quotas.QuotaExceeded:
                await s.rollback()
                return False
    assert sorted(await asyncio.gather(attempt(1), attempt(2))) == [False, True]


async def test_admin_request_history_does_not_expose_dialog_text(session, user_factory, settings):
    from app.admin.requests import history
    admin = await user_factory(user_id=settings.owner_id)
    session.add(RequestStat(user_id=314, model_slug="test-model", kind="chat", status="ok", tokens_in=7, tokens_out=8, created_at=datetime.utcnow()))
    await session.commit()
    callback = SimpleNamespace(data="a:reqhistory:0", message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    await history(callback, session, admin, settings)
    text = callback.message.edit_text.await_args.args[0]
    assert "314" in text and "test-model" in text and "7/8" in text
    assert "Без текстов" in text


async def test_explicit_disable_is_not_toggle(session, user_factory, settings):
    from app.admin.settings import cb_set_payments
    admin = await user_factory(user_id=settings.owner_id)
    await settings_service.set_value(session, "payments_enabled", False)
    await session.commit()
    cb = SimpleNamespace(data="a:payments_off", message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    await cb_set_payments(cb, session, admin, settings)
    assert not await settings_service.payments_enabled(session)


async def test_new_fixed_rate_ignores_old_database_setting(session, user_factory, settings):
    user = await user_factory(user_id=31411)
    await settings_service.set_value(session, "payments_enabled", True)
    await settings_service.set_value(session, "nc_per_star", 9000)
    invoice = payments.build_credit_invoice(user.telegram_id, 10)
    assert invoice["payload"] == "nc:31411:10:3000"
    assert "30000 NC" in invoice["description"]
    query = SimpleNamespace(invoice_payload=invoice["payload"], total_amount=10, currency="XTR")
    await payments.validate_precheckout(session, user, query, settings)
    query.invoice_payload = "nc:31411:10:9000"
    with pytest.raises(payments.PaymentError, match="Курс изменился"):
        await payments.validate_precheckout(session, user, query, settings)


async def test_successful_old_credit_payment_is_honoured_once(session, user_factory, settings):
    user = await user_factory(user_id=31412)
    event = SimpleNamespace(invoice_payload="nc:31412:2:1000", total_amount=2, currency="XTR", telegram_payment_charge_id="old-credit-charge")
    result = await payments.process_successful_payment(session, user, event, settings)
    assert result.status == "activated" and user.credits == Decimal(2000)
    again = await payments.process_successful_payment(session, user, event, settings)
    assert again.status == "duplicate" and user.credits == Decimal(2000)


def test_invoice_rate_bounds():
    assert payments.build_credit_invoice(5, 10000)["payload"] == "nc:5:10000:3000"
    for stars in (0, 10001, -1):
        with pytest.raises(payments.PaymentError):
            payments.build_credit_invoice(5, stars)
    with pytest.raises(payments.PaymentError):
        payments.build_credit_invoice(0, 1)


async def test_subscription_screen_uses_configured_terms_and_mentions_paid_free_models(session, user_factory, settings):
    from app.handlers.subscriptions import show_subscriptions
    user = await user_factory(user_id=31413)
    settings.premium_price_stars = 110
    settings.premium_credits = 12345
    settings.premium_duration_days = 40
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    await show_subscriptions(callback, session, user, settings)
    text = callback.message.edit_text.await_args.args[0]
    assert "110 ⭐ / 40 дней" in text and "12345 AI-кредитов" in text
    assert "запросы расходуют NC" in text


async def test_topup_menu_shows_fixed_rate_even_if_legacy_setting_exists(session, user_factory):
    from app.handlers.subscriptions import cb_buy_credits
    await settings_service.set_value(session, "payments_enabled", True)
    await settings_service.set_value(session, "nc_per_star", 999)
    cb = SimpleNamespace(message=SimpleNamespace(answer=AsyncMock()), answer=AsyncMock())
    state = SimpleNamespace(set_state=AsyncMock())
    await cb_buy_credits(cb, session, state)
    text = cb.message.answer.await_args.args[0]
    assert "1 ⭐ → 3000 NC" in text and "100 ⭐ → 300000 NC" in text


def test_economy_example_matches_pricing(settings):
    from app.ai.pricing import charge_for_model, credits_to_usd
    model = SimpleNamespace(price_in=0, price_out=0, price_reasoning=None, is_free=True)
    _, cost = charge_for_model(model, 1000, 500, 0, Decimal("10"), settings)
    assert cost == Decimal("15")
    assert Decimal(payments.NC_PER_STAR) / cost == 200
    assert credits_to_usd(Decimal(payments.NC_PER_STAR), settings) == Decimal("0.030000")
