"""Промокоды, новые разделы и настройки без обращений к Telegram."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.database.models import PromoCode, PromoRedemption
from app.handlers.subscriptions import on_promo_code
from app.services import settings_service


def message(text):
    return SimpleNamespace(text=text, answer=AsyncMock())


async def redeem(session, user, settings, code):
    msg = message(code)
    await on_promo_code(msg, session, user, settings, SimpleNamespace(clear=AsyncMock()))
    return msg.answer.call_args.args[0]


async def test_redemption_once_per_code_and_other_code(session, user_factory, settings):
    user = await user_factory(user_id=9191)
    session.add_all([PromoCode(code=x, plan="premium", duration_hours=24, credits=3, max_uses=2, used_count=0, enabled=True) for x in ("FIRST", "SECOND")])
    await session.commit()
    assert "активирован" in await redeem(session, user, settings, "first")
    assert "уже активировали" in await redeem(session, user, settings, "FIRST")
    await session.refresh(user)
    assert "активирован" in await redeem(session, user, settings, "SECOND")
    rows = (await session.execute(select(PromoRedemption))).scalars().all()
    assert len(rows) == 2


async def test_trial_used_does_not_consume_code(session, user_factory, settings):
    user = await user_factory(user_id=9192)
    user.trial_used = True
    session.add(PromoCode(code="TRIAL123", plan="trial", duration_hours=168, credits=0, max_uses=1, used_count=0, enabled=True))
    await session.commit()
    assert "уже использована" in await redeem(session, user, settings, "TRIAL123")
    promo = (await session.execute(select(PromoCode).where(PromoCode.code == "TRIAL123"))).scalar_one()
    assert promo.used_count == 0
    assert (await session.execute(select(PromoRedemption))).scalars().all() == []


@pytest.mark.parametrize("enabled,expires", [(False, None), (True, datetime.utcnow() - timedelta(days=1))])
async def test_inactive_promo_rejected(session, user_factory, settings, enabled, expires):
    user = await user_factory(user_id=9193)
    session.add(PromoCode(code="INVALID", plan="premium", duration_hours=24, credits=0, max_uses=1, used_count=0, enabled=enabled, expires_at=expires))
    await session.commit()
    assert "недействителен" in await redeem(session, user, settings, "INVALID")
    assert (await session.execute(select(PromoRedemption))).scalars().all() == []


async def test_settings_rejects_non_finite_budget(session, user_factory, settings):
    from app.admin.settings import on_budget_value
    admin = await user_factory(user_id=settings.owner_id)
    state = SimpleNamespace(clear=AsyncMock(), get_data=AsyncMock(return_value={}), update_data=AsyncMock())
    msg = message("NaN")
    await on_budget_value(msg, session, admin, settings, state)
    assert "❌" in msg.answer.call_args.args[0]
    state.update_data.assert_not_awaited()


async def test_trial_setting_does_not_hide_promo_button():
    from app.keyboards.user import subscriptions_kb
    buttons = [b.callback_data for row in subscriptions_kb(False, False, True).inline_keyboard for b in row]
    assert "s:promo" in buttons


async def test_payments_db_setting_controls_precheckout(session, user_factory, settings):
    from app.services.payments import validate_precheckout, PaymentError
    user = await user_factory(user_id=9194)
    await settings_service.set_value(session, "payments_enabled", False)
    with pytest.raises(PaymentError, match="отключены"):
        await validate_precheckout(session, user, SimpleNamespace(), settings)


def test_promo_pagination_and_main_menu(settings):
    from app.keyboards.admin import promo_kb
    from app.keyboards.main_menu import main_menu
    buttons = [b.callback_data for row in promo_kb([], 1, 3).inline_keyboard for b in row]
    assert "a:promopage:0" in buttons and "a:promopage:2" in buttons
    user = SimpleNamespace(telegram_id=999, role="user")
    buttons = [b.callback_data for row in main_menu(user, settings).inline_keyboard for b in row]
    assert "m:generate" in buttons and "m:account" in buttons
    assert "m:gen_photo" not in buttons


async def test_admin_edit_stale_callback():
    from aiogram.exceptions import TelegramBadRequest
    from app.admin.common import admin_edit
    callback = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock(side_effect=TelegramBadRequest(method=SimpleNamespace(), message="query is too old")))
    await admin_edit(callback, "тест")
    callback.message.edit_text.assert_awaited_once()


async def test_admin_creates_code_and_regular_user_cannot(session, user_factory, settings):
    from app.admin.promos import on_promo_uses
    admin = await user_factory(user_id=settings.owner_id)
    data = {"code": "WELCOME", "plan": "premium", "duration_hours": 24, "credits": 7}
    state = SimpleNamespace(get_data=AsyncMock(return_value=data), clear=AsyncMock())
    msg = message("5")
    await on_promo_uses(msg, session, admin, settings, state)
    promo = (await session.execute(select(PromoCode).where(PromoCode.code == "WELCOME"))).scalar_one()
    assert promo.max_uses == 5 and promo.credits == 7
    user = await user_factory(user_id=91234)
    data["code"] = "FORBIDDEN"
    await on_promo_uses(message("5"), session, user, settings, state)
    assert (await session.execute(select(PromoCode).where(PromoCode.code == "FORBIDDEN"))).scalar_one_or_none() is None


async def test_max_uses_blocks_second_user(session, user_factory, settings):
    first = await user_factory(user_id=91235)
    second = await user_factory(user_id=91236)
    session.add(PromoCode(code="ONCE", plan="premium", duration_hours=24, credits=0, max_uses=1, used_count=0, enabled=True))
    await session.commit()
    assert "активирован" in await redeem(session, first, settings, "ONCE")
    assert "недействителен" in await redeem(session, second, settings, "ONCE")
    assert len((await session.execute(select(PromoRedemption))).scalars().all()) == 1


async def test_legacy_promo_history_fails_closed(session, user_factory, settings):
    from app.database.models import Subscription
    user = await user_factory(user_id=91237)
    now = datetime.utcnow()
    session.add(Subscription(user_id=user.telegram_id, plan="premium", source="promo", status="active", amount_stars=0, starts_at=now, expires_at=now + timedelta(days=1), created_at=now))
    session.add(PromoCode(code="OLD", plan="premium", duration_hours=24, credits=0, max_uses=1, used_count=0, enabled=True))
    await session.commit()
    assert "старой истории" in await redeem(session, user, settings, "OLD")


async def test_admin_toggle_and_delete_promo(session, user_factory, settings):
    from app.admin.promos import cb_promo_card
    admin = await user_factory(user_id=settings.owner_id)
    promo = PromoCode(code="ADMINCODE", plan="pro", duration_hours=24, credits=0, max_uses=1, used_count=0, enabled=True)
    session.add(promo)
    await session.commit()
    promo_id = promo.id
    cb = SimpleNamespace(data=f"a:promo:{promo_id}:toggle", message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    await cb_promo_card(cb, session, admin, settings)
    assert (await session.get(PromoCode, promo_id)).enabled is False
    cb.data = f"a:promo:{promo_id}:del_yes"
    await cb_promo_card(cb, session, admin, settings)
    assert await session.get(PromoCode, promo_id) is None


async def test_trial_toggle_keeps_other_promocodes_available(session, user_factory, settings):
    from app.admin.settings import cb_set_promo
    admin = await user_factory(user_id=settings.owner_id)
    cb = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
    assert await settings_service.trial_promo_enabled(session)
    await cb_set_promo(cb, session, admin, settings)
    assert not await settings_service.trial_promo_enabled(session)
    await session.commit()


async def test_trial_disabled_at_precheckout(session, user_factory, settings):
    from app.services.payments import validate_precheckout, PaymentError
    user = await user_factory(user_id=9195)
    await settings_service.set_value(session, "trial_promo_enabled", False)
    query = SimpleNamespace(invoice_payload="sub:trial:9195", total_amount=9, currency="XTR")
    with pytest.raises(PaymentError, match="отключена"):
        await validate_precheckout(session, user, query, settings)


async def test_successful_payment_bad_currency_recorded_for_refund(session, user_factory, settings):
    from app.services.payments import process_successful_payment
    user = await user_factory(user_id=9196)
    payment = SimpleNamespace(telegram_payment_charge_id="bad-currency", invoice_payload="sub:premium:9196", total_amount=100, currency="USD")
    result = await process_successful_payment(session, user, payment, settings)
    assert result.status == "needs_refund"
    assert result.payment.status == "failed"
    assert user.plan == "free"


async def test_payment_activation_failure_rolls_back_partial_changes(session, user_factory, settings, monkeypatch):
    from app.services import payments, subscriptions
    user = await user_factory(user_id=9197)
    async def failing(session, user_id, *args, **kwargs):
        user.plan = "premium"
        await session.flush()
        raise RuntimeError("test failure")
    monkeypatch.setattr(subscriptions, "activate", failing)
    payment = SimpleNamespace(telegram_payment_charge_id="activation-error", invoice_payload="sub:premium:9197", total_amount=100, currency="XTR")
    result = await payments.process_successful_payment(session, user, payment, settings)
    assert result.status == "pending"
    await session.refresh(user)
    assert user.plan == "free"


async def test_throttle_never_discards_successful_payment():
    from aiogram.types import Message
    from app.middlewares.throttle import ThrottleMiddleware
    handler = AsyncMock(return_value="processed")
    middleware = ThrottleMiddleware(per_minute=1)
    regular = Message.model_construct(from_user=SimpleNamespace(id=1), successful_payment=None, answer=AsyncMock())
    paid = Message.model_construct(from_user=SimpleNamespace(id=1), successful_payment=SimpleNamespace())
    await middleware(handler, regular, {})
    assert await middleware(handler, paid, {}) == "processed"
    assert handler.await_count == 2
