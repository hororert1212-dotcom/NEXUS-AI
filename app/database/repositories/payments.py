"""Репозиторий платежей и подписок."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import func, select

from app.database.models import (
    Payment,
    PaymentStatus,
    Subscription,
    SubSource,
    SubStatus,
)

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession


async def create_payment(
    session: "AsyncSession",
    user_id: int,
    charge_id: str,
    payload: str,
    amount_stars: int,
    plan: str,
    status: str = PaymentStatus.PENDING.value,
    note: Optional[str] = None,
) -> tuple[Payment, bool]:
    """Создаёт платёж. Возвращает (платёж, создан_ли) — идемпотентно
    по telegram_payment_charge_id (защита от повторного начисления)."""
    existing = await get_payment_by_charge(session, charge_id)
    if existing is not None:
        return existing, False
    payment = Payment(
        user_id=user_id,
        telegram_payment_charge_id=charge_id,
        invoice_payload=payload,
        amount_stars=amount_stars,
        plan=plan,
        status=status,
        note=note,
        created_at=datetime.utcnow(),
    )
    from sqlalchemy.exc import IntegrityError

    try:
        async with session.begin_nested():
            session.add(payment)
            await session.flush()
        return payment, True
    except IntegrityError:
        # Два одновременных уведомления об одном списании.
        existing = await get_payment_by_charge(session, charge_id)
        if existing is None:
            raise
        return existing, False


async def get_payment_by_charge(
    session: "AsyncSession", charge_id: str
) -> Optional[Payment]:
    stmt = select(Payment).where(Payment.telegram_payment_charge_id == charge_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_user_payments(
    session: "AsyncSession", user_id: int, limit: int = 10
) -> list[Payment]:
    stmt = (
        select(Payment)
        .where(Payment.user_id == user_id)
        .order_by(Payment.created_at.desc())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars())


async def payments_sum_stars(
    session: "AsyncSession", since: Optional[datetime] = None
) -> int:
    stmt = select(func.coalesce(func.sum(Payment.amount_stars), 0)).where(
        Payment.status.in_(
            [PaymentStatus.COMPLETED.value, PaymentStatus.PENDING_ACTIVATION.value]
        )
    )
    if since is not None:
        stmt = stmt.where(Payment.created_at >= since)
    return int((await session.execute(stmt)).scalar() or 0)


async def payments_by_plan(
    session: "AsyncSession", since: Optional[datetime] = None
) -> dict[str, dict[str, int]]:
    stmt = (
        select(Payment.plan, func.count(Payment.id), func.coalesce(func.sum(Payment.amount_stars), 0))
        .where(
            Payment.status.in_(
                [PaymentStatus.COMPLETED.value, PaymentStatus.PENDING_ACTIVATION.value]
            )
        )
        .group_by(Payment.plan)
    )
    if since is not None:
        stmt = stmt.where(Payment.created_at >= since)
    rows = (await session.execute(stmt)).all()
    return {plan: {"count": int(cnt), "stars": int(stars)} for plan, cnt, stars in rows}  # type: ignore[misc]


# --- Подписки ---


async def get_active_subscription(
    session: "AsyncSession", user_id: int, now: Optional[datetime] = None
) -> Optional[Subscription]:
    now = now or datetime.utcnow()
    stmt = (
        select(Subscription)
        .where(
            Subscription.user_id == user_id,
            Subscription.status == SubStatus.ACTIVE.value,
            Subscription.expires_at > now,
        )
        .order_by(Subscription.expires_at.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_user_subscriptions(
    session: "AsyncSession", user_id: int, limit: int = 10
) -> list[Subscription]:
    stmt = (
        select(Subscription)
        .where(Subscription.user_id == user_id)
        .order_by(Subscription.created_at.desc())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars())


async def subscription_stats(
    session: "AsyncSession", since: Optional[datetime] = None
) -> dict:
    """Статистика подписок для админ-панели."""
    result: dict = {}
    # Активные по тарифам
    stmt = (
        select(Subscription.plan, func.count(Subscription.id))
        .where(Subscription.status == SubStatus.ACTIVE.value, Subscription.expires_at > datetime.utcnow())
        .group_by(Subscription.plan)
    )
    result["active_by_plan"] = {
        plan: int(cnt) for plan, cnt in (await session.execute(stmt)).all()
    }
    # Оплаченные покупки по тарифам
    stmt = (
        select(Subscription.plan, func.count(Subscription.id))
        .where(Subscription.source == SubSource.PURCHASE.value)
        .group_by(Subscription.plan)
    )
    if since is not None:
        stmt = stmt.where(Subscription.created_at >= since)
    result["purchases_by_plan"] = {
        plan: int(cnt) for plan, cnt in (await session.execute(stmt)).all()
    }
    # Ручные выдачи
    stmt = select(func.count(Subscription.id)).where(
        Subscription.source == SubSource.MANUAL.value
    )
    if since is not None:
        stmt = stmt.where(Subscription.created_at >= since)
    result["manual_grants"] = int((await session.execute(stmt)).scalar() or 0)
    # Истёкшие
    stmt = select(func.count(Subscription.id)).where(
        Subscription.status == SubStatus.EXPIRED.value
    )
    if since is not None:
        stmt = stmt.where(Subscription.created_at >= since)
    result["expired"] = int((await session.execute(stmt)).scalar() or 0)
    # Заканчиваются сегодня (до конца суток UTC)
    from datetime import timedelta

    day_end = datetime.utcnow().replace(hour=23, minute=59, second=59)
    stmt = select(func.count(Subscription.id)).where(
        Subscription.status == SubStatus.ACTIVE.value,
        Subscription.expires_at <= day_end,
        Subscription.expires_at > datetime.utcnow(),
    )
    result["expiring_today"] = int((await session.execute(stmt)).scalar() or 0)
    # Уникальные покупатели
    stmt = select(func.count(func.distinct(Subscription.user_id))).where(
        Subscription.source == SubSource.PURCHASE.value
    )
    if since is not None:
        stmt = stmt.where(Subscription.created_at >= since)
    result["unique_buyers"] = int((await session.execute(stmt)).scalar() or 0)
    # Продления (несколько покупок у одного пользователя)
    stmt = (
        select(Subscription.user_id)
        .where(Subscription.source == SubSource.PURCHASE.value)
        .group_by(Subscription.user_id)
        .having(func.count(Subscription.id) > 1)
    )
    result["renewals"] = len(list((await session.execute(stmt)).scalars()))
    return result
