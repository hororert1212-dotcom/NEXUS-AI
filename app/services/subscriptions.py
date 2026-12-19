"""Подписки: активация, продление, истечение, ручная выдача."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Optional

from sqlalchemy import select, update

from app.config import Settings, get_settings
from app.database.models import (
    CreditTransaction,
    Plan,
    Subscription,
    SubSource,
    SubStatus,
    TxKind,
    User,
)
from app.services import credits as credits_service

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession


class TrialAlreadyUsed(Exception):
    """TRIAL уже был активирован этим пользователем (однократная акция)."""


class DuplicateSubscription(Exception):
    """Подписка уже активирована для этого платежа."""


def plan_duration(settings: Settings, plan: str) -> timedelta:
    plan = plan.lower()
    if plan == Plan.TRIAL.value:
        return timedelta(hours=settings.trial_duration_hours)  # 168 ч = 7 дней
    if plan == Plan.PREMIUM.value:
        return timedelta(days=settings.premium_duration_days)
    if plan == Plan.PRO.value:
        return timedelta(days=settings.pro_duration_days)
    return timedelta(0)


def plan_credits(settings: Settings, plan: str) -> int:
    plan = plan.lower()
    if plan == Plan.TRIAL.value:
        return settings.trial_credits
    if plan == Plan.PREMIUM.value:
        return settings.premium_credits
    if plan == Plan.PRO.value:
        return settings.pro_credits
    return 0


def trial_eligible(user: User, settings: Settings) -> bool:
    """Право на пробную подписку: только для новых пользователей."""
    if user.trial_used:
        return False
    from app.services.limits import effective_plan

    return effective_plan(user, settings) is Plan.FREE


async def activate(
    session: "AsyncSession",
    user_id: int,
    plan: str,
    duration: timedelta,
    source: str,
    *,
    charge_id: Optional[str] = None,
    amount_stars: int = 0,
    created_by: Optional[int] = None,
    now: Optional[datetime] = None,
) -> Subscription:
    """Атомарная активация подписки.

    - TRIAL: только один раз на пользователя (trial_used не сбрасывается
      даже при удалении чата с ботом).
    - charge_id уникален — повторное событие платежа не активирует дважды.
    """
    now = now or datetime.utcnow()
    user = await session.get(User, user_id)
    if user is None:
        raise ValueError("Пользователь не найден")

    if plan == Plan.TRIAL.value:
        if user.trial_used:
            raise TrialAlreadyUsed("Пробная подписка уже использована")
        user.trial_used = True

    if charge_id is not None:
        exists = (
            await session.execute(
                select(Subscription.id).where(
                    Subscription.payment_charge_id == charge_id
                )
            )
        ).scalar_one_or_none()
        if exists is not None:
            raise DuplicateSubscription("Платёж уже обработан")

    starts = now
    expires = now + duration
    sub = Subscription(
        user_id=user_id,
        plan=plan,
        source=source,
        amount_stars=amount_stars,
        starts_at=starts,
        expires_at=expires,
        status=SubStatus.ACTIVE.value,
        payment_charge_id=charge_id,
        created_by=created_by,
        created_at=now,
    )
    session.add(sub)

    user.plan = plan
    user.plan_expires_at = expires

    # Начисление AI-кредитов тарифа
    credits_amount = plan_credits(get_settings(), plan)
    if credits_amount > 0:
        user.credits = Decimal(user.credits) + Decimal(credits_amount)
        session.add(
            CreditTransaction(
                user_id=user_id,
                delta=Decimal(credits_amount),
                balance_after=Decimal(user.credits),
                kind=TxKind.ACCRUAL.value,
                reason=f"Активация тарифа {plan.upper()}",
                created_at=now,
            )
        )
    await session.flush()
    return sub


async def grant_manual(
    session: "AsyncSession",
    user_id: int,
    plan: str,
    duration: timedelta,
    admin_id: int,
    now: Optional[datetime] = None,
) -> Subscription:
    """Ручная выдача подписки администратором (не считается покупкой)."""
    return await activate(
        session,
        user_id,
        plan,
        duration,
        SubSource.MANUAL.value,
        created_by=admin_id,
        now=now,
    )


async def cancel(
    session: "AsyncSession",
    subscription_id: int,
    reason: str = "отменено администратором",
) -> Optional[Subscription]:
    """Отмена подписки: пользователь возвращается на FREE."""
    sub = await session.get(Subscription, subscription_id)
    if sub is None or sub.status != SubStatus.ACTIVE.value:
        return None
    sub.status = SubStatus.CANCELLED.value
    user = await session.get(User, sub.user_id)
    if user is not None and user.plan == sub.plan:
        user.plan = Plan.FREE.value
        user.plan_expires_at = None
    await session.flush()
    return sub


async def expire_due(
    session: "AsyncSession", now: Optional[datetime] = None
) -> list[Subscription]:
    """Помечает истёкшие подписки и возвращает FREE-пользователей.

    Используется планировщиком; идемпотентно.
    """
    now = now or datetime.utcnow()
    stmt = select(Subscription).where(
        Subscription.status == SubStatus.ACTIVE.value,
        Subscription.expires_at <= now,
    )
    expired = list((await session.execute(stmt)).scalars())
    for sub in expired:
        sub.status = SubStatus.EXPIRED.value
        user = await session.get(User, sub.user_id)
        if (
            user is not None
            and user.plan == sub.plan
            and (user.plan_expires_at is None or user.plan_expires_at <= now)
        ):
            user.plan = Plan.FREE.value
            user.plan_expires_at = None
    if expired:
        await session.flush()
    return expired


async def extend(
    session: "AsyncSession", subscription_id: int, hours: int
) -> Optional[Subscription]:
    """Продление подписки на N часов (от текущего окончания или теперь)."""
    sub = await session.get(Subscription, subscription_id)
    if sub is None:
        return None
    base = sub.expires_at if sub.expires_at > datetime.utcnow() else datetime.utcnow()
    sub.expires_at = base + timedelta(hours=hours)
    user = await session.get(User, sub.user_id)
    if user is not None and user.plan == sub.plan:
        user.plan_expires_at = sub.expires_at
    await session.flush()
    return sub


def format_time_left(expires: Optional[datetime], now: Optional[datetime] = None) -> str:
    """Человекочитаемый остаток времени подписки."""
    if expires is None:
        return "—"
    now = now or datetime.utcnow()
    delta = expires - now
    if delta.total_seconds() <= 0:
        return "истекла"
    days = delta.days
    hours, rem = divmod(delta.seconds, 3600)
    minutes = rem // 60
    parts = []
    if days:
        parts.append(f"{days} д")
    if hours:
        parts.append(f"{hours} ч")
    if minutes and not days:
        parts.append(f"{minutes} мин")
    return " ".join(parts)
