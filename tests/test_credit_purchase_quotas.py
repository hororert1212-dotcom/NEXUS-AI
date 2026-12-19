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
    query = SimpleNamespace(invoice_payload=invoice["payload"], total_amount=1, currency="XTR")
    await payments.validate_precheckout(session, user, query, settings)
    query.total_amount = 2
    with pytest.raises(payments.PaymentError):
        await payments.validate_precheckout(session, user, query, settings)
    with pytest.raises(payments.PaymentError):
        payments.build_credit_invoice(user.telegram_id, 0)


async def test_credit_payment_once(session, user_factory, settings):
    user = await user_factory(user_id=31402)
    event = SimpleNamespace(invoice_payload="nc:31402:1:1000", total_amount=1, currency="XTR", telegram_payment_charge_id="nc-charge")
    result = await payments.process_successful_payment(session, user, event, settings)
    assert result.status == "activated" and user.credits == Decimal(1000)
    result = await payments.process_successful_payment(session, user, event, settings)
    assert result.status == "duplicate" and user.credits == Decimal(1000)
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
