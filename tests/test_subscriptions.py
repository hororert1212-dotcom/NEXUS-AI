"""Тесты подписок: 168 часов, статистика, ручная выдача (п. 8, 20)."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from app.services import subscriptions as subs_service


async def test_trial_duration_168_hours(session, user_factory, settings):
    """8. Истечение TRIAL через 168 часов (ровно 7 дней)."""
    user = await user_factory(user_id=1300)
    sub = await subs_service.activate(
        session,
        user.telegram_id,
        "trial",
        subs_service.plan_duration(settings, "trial"),
        "purchase",
        charge_id="s_1",
    )
    await session.commit()

    duration = sub.expires_at - sub.starts_at
    assert duration == timedelta(hours=168)

    # До срока — активен
    assert subs_service.trial_eligible(user, settings) is False  # уже активирован
    from app.services.limits import effective_plan

    assert effective_plan(user, settings).value == "trial"

    # После 168 часов — FREE
    expired = await subs_service.expire_due(
        session, now=sub.expires_at + timedelta(minutes=1)
    )
    await session.commit()
    assert len(expired) == 1
    await session.refresh(user)
    assert user.plan == "free"
    assert effective_plan(user, settings).value == "free"


async def test_expired_subscription_detected(session, user_factory, settings):
    """Подписка истекает даже без планировщика при чтении тарифа."""
    user = await user_factory(user_id=1301, plan="premium")
    user.plan_expires_at = datetime.utcnow() - timedelta(hours=1)
    await session.flush()

    from app.services.limits import effective_plan

    assert effective_plan(user, settings).value == "free"


async def test_subscription_stats(session, user_factory, settings):
    """20. Статистика подписок: покупки vs ручные выдачи."""
    from app.database.repositories import payments as payments_repo

    u1 = await user_factory(user_id=1310)
    u2 = await user_factory(user_id=1311)
    u3 = await user_factory(user_id=1312)

    # Оплаченная покупка
    await subs_service.activate(
        session, u1.telegram_id, "premium",
        timedelta(days=30), "purchase",
        charge_id="p_1", amount_stars=99,
    )
    # Ручная выдача администратором (не считается покупкой)
    await subs_service.grant_manual(
        session, u2.telegram_id, "pro", timedelta(days=30), admin_id=42
    )
    # Ещё одна покупка тому же пользователю (продление)
    await subs_service.activate(
        session, u1.telegram_id, "premium",
        timedelta(days=30), "purchase",
        charge_id="p_2", amount_stars=99,
    )
    await session.commit()

    stats = await payments_repo.subscription_stats(session)
    assert stats["purchases_by_plan"].get("premium") == 2
    assert stats["manual_grants"] == 1  # ручная выдача отдельно
    assert stats["unique_buyers"] == 1
    assert stats["renewals"] == 1  # у u1 две покупки -> продление
    assert stats["active_by_plan"].get("premium", 0) >= 1
    assert stats["active_by_plan"].get("pro", 0) == 1


async def test_cancel_subscription(session, user_factory, settings):
    """Отмена подписки возвращает FREE."""
    user = await user_factory(user_id=1320)
    sub = await subs_service.activate(
        session, user.telegram_id, "premium",
        timedelta(days=30), "manual", created_by=42,
    )
    await session.commit()

    await subs_service.cancel(session, sub.id)
    await session.commit()
    await session.refresh(user)
    assert user.plan == "free"
    assert sub.status == "cancelled"


async def test_manual_grant_grants_credits(session, user_factory, settings):
    """Ручная выдача начисляет кредиты тарифа."""
    user = await user_factory(user_id=1330, credits="0")
    await subs_service.grant_manual(
        session, user.telegram_id, "premium", timedelta(days=30), admin_id=42
    )
    await session.commit()
    await session.refresh(user)
    assert Decimal(user.credits) == Decimal(settings.premium_credits)


async def test_format_time_left():
    """Человекочитаемый остаток времени."""
    now = datetime.utcnow()
    assert subs_service.format_time_left(None, now) == "—"
    assert subs_service.format_time_left(now - timedelta(hours=1), now) == "истекла"
    left = subs_service.format_time_left(now + timedelta(days=2, hours=3), now)
    assert "2 д" in left and "3 ч" in left


async def test_stats_text_renders_all_periods(session, user_factory):
    """_stats_text не падает ни на одном периоде.

    Регрессия: из-за «+ [» вместо «*[» клик по «Статистика подписок»
    в админке ронял TypeError: bad operand type for unary +: 'list'.
    """
    from app.admin.subscriptions import PERIODS, _stats_text

    await user_factory(user_id=1001)  # есть кого считать

    for period in [*PERIODS, "unknown-period"]:
        text = await _stats_text(session, period)
        assert "Статистика подписок" in text
        assert "Активные подписки" in text
        assert "Конверсия" in text
