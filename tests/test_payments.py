"""Тесты покупки TRIAL и платежей Telegram Stars (п. 5–7 чек-листа)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services import payments as payments_service
from app.services import subscriptions as subs_service


def make_payment(
    charge_id: str = "chg_001",
    payload: str = "sub:trial:1200",
    amount: int = 9,
    currency: str = "XTR",
) -> SimpleNamespace:
    return SimpleNamespace(
        telegram_payment_charge_id=charge_id,
        invoice_payload=payload,
        total_amount=amount,
        currency=currency,
    )


async def test_trial_purchase_9_stars(session, user_factory, settings):
    """5. Покупка TRIAL за 9 Stars активирует подписку и кредиты."""
    user = await user_factory(user_id=1200, plan="free")
    outcome = await payments_service.process_successful_payment(
        session, user, make_payment(), settings
    )
    await session.commit()

    assert outcome.status == "activated"
    assert outcome.plan == "trial"

    from app.database.repositories import payments as payments_repo

    sub = await payments_repo.get_active_subscription(session, 1200)
    assert sub is not None
    assert sub.plan == "trial"
    assert sub.amount_stars == 9
    # 168 часов = 7 дней
    delta = sub.expires_at - sub.starts_at
    assert delta.total_seconds() == pytest.approx(168 * 3600, abs=60)

    await session.refresh(user)
    assert user.trial_used is True
    assert Decimal(user.credits) == Decimal(settings.trial_credits)

    payment = await payments_repo.get_payment_by_charge(session, "chg_001")
    assert payment is not None
    assert payment.status == "completed"
    assert payment.amount_stars == 9
    assert payment.currency == "XTR"


async def test_duplicate_payment_event(session, user_factory, settings):
    """7. Повторное получение одного платежного события."""
    user = await user_factory(user_id=1202, plan="free")
    payment = make_payment(charge_id="chg_dup", payload="sub:trial:1202")

    out1 = await payments_service.process_successful_payment(
        session, user, payment, settings
    )
    await session.commit()
    out2 = await payments_service.process_successful_payment(
        session, user, payment, settings
    )
    await session.commit()

    assert out1.status == "activated", out1.message
    assert out2.status == "duplicate"

    from app.database.models import Subscription
    from sqlalchemy import func, select

    count = int(
        (
            await session.execute(
                select(func.count(Subscription.id)).where(
                    Subscription.user_id == 1202
                )
            )
        ).scalar()
        or 0
    )
    assert count == 1  # ровно одна подписка


async def test_precheckout_validation(session, user_factory, settings):
    """Валидация PreCheckoutQuery: сумма, валюта, владелец счёта."""
    user = await user_factory(user_id=1203, plan="free")

    # Верный запрос
    good = SimpleNamespace(
        invoice_payload="sub:trial:1203",
        invoice=SimpleNamespace(prices=[SimpleNamespace(amount=9)]),
        currency="XTR",
    )
    await payments_service.validate_precheckout(session, user, good, settings)

    # Неверная сумма
    bad_amount = SimpleNamespace(
        invoice_payload="sub:trial:1203",
        invoice=SimpleNamespace(prices=[SimpleNamespace(amount=5)]),
        currency="XTR",
    )
    with pytest.raises(payments_service.PaymentError):
        await payments_service.validate_precheckout(
            session, user, bad_amount, settings
        )

    # Чужой счёт
    foreign = SimpleNamespace(
        invoice_payload="sub:trial:999999",
        invoice=SimpleNamespace(prices=[SimpleNamespace(amount=9)]),
        currency="XTR",
    )
    with pytest.raises(payments_service.PaymentError):
        await payments_service.validate_precheckout(session, user, foreign, settings)

    # Неверная валюта
    bad_currency = SimpleNamespace(
        invoice_payload="sub:trial:1203",
        invoice=SimpleNamespace(prices=[SimpleNamespace(amount=9)]),
        currency="USD",
    )
    with pytest.raises(payments_service.PaymentError):
        await payments_service.validate_precheckout(
            session, user, bad_currency, settings
        )


async def test_trial_expired_then_rejected(session, user_factory, settings):
    """TRIAL после истечения не покупается повторно."""
    user = await user_factory(user_id=1204, plan="free")
    await payments_service.process_successful_payment(
        session, user,
        make_payment(charge_id="chg_t1", payload="sub:trial:1204"),
        settings,
    )
    await session.commit()

    # Имитируем истечение: пробный период прошёл
    from datetime import timedelta

    await subs_service.expire_due(
        session, now=datetime.utcnow() + timedelta(hours=169)
    )
    await session.commit()
    await session.refresh(user)
    assert user.plan == "free"
    assert user.trial_used is True

    # Повторная покупка TRIAL должна быть отклонена
    outcome = await payments_service.process_successful_payment(
        session, user,
        make_payment(charge_id="chg_t2", payload="sub:trial:1204"),
        settings,
    )
    await session.commit()
    assert outcome.status == "needs_refund"

    from app.database.models import Subscription
    from sqlalchemy import func, select

    count = int(
        (
            await session.execute(
                select(func.count(Subscription.id)).where(
                    Subscription.user_id == 1204
                )
            )
        ).scalar()
        or 0
    )
    assert count == 1
