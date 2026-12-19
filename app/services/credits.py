"""AI-кредиты NEXUS Credits (NC).

1000 NC = 0.01 USD расходов на API (курс задаётся настройкой
usd_per_credit). Вычисления — только через Decimal, без float.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Optional

from sqlalchemy import select, update

from app.config import Settings, get_settings
from app.core.permissions import Role
from app.database.models import CreditTransaction, TxKind, User

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession


class InsufficientCredits(Exception):
    """Недостаточно AI-кредитов для операции."""

    def __init__(self, needed: Decimal, balance: Decimal):
        self.needed = needed
        self.balance = balance
        super().__init__(
            f"Недостаточно кредитов: нужно {needed}, доступно {balance}"
        )


async def balance(session: "AsyncSession", user_id: int) -> Decimal:
    user = await session.get(User, user_id)
    if user is None:
        return Decimal("0")
    return Decimal(user.credits)


async def _add_tx(
    session: "AsyncSession",
    user: User,
    delta: Decimal,
    kind: str,
    reason: str,
) -> CreditTransaction:
    new_balance = Decimal(user.credits) + delta
    if new_balance < 0:
        raise InsufficientCredits(needed=-delta, balance=Decimal(user.credits))
    user.credits = new_balance
    tx = CreditTransaction(
        user_id=user.telegram_id,
        delta=delta,
        balance_after=new_balance,
        kind=kind,
        reason=reason[:255],
        created_at=datetime.utcnow(),
    )
    session.add(tx)
    await session.flush()
    return tx


async def accrue(
    session: "AsyncSession",
    user_id: int,
    amount: Decimal,
    kind: str = TxKind.ACCRUAL.value,
    reason: str = "",
) -> Optional[CreditTransaction]:
    """Начисление кредитов (подписка, акция, ручное начисление)."""
    user = await session.get(User, user_id)
    if user is None or amount <= 0:
        return None
    return await _add_tx(session, user, Decimal(amount), kind, reason)


async def reserve(
    session: "AsyncSession",
    user_id: int,
    amount: Decimal,
    reason: str = "запрос ИИ",
) -> Decimal:
    """Резервирует кредиты перед запросом (списание по факту ниже)."""
    amount = Decimal(amount)
    if amount <= 0:
        return Decimal("0")
    user = await session.get(User, user_id)
    if user is None:
        raise InsufficientCredits(needed=amount, balance=Decimal("0"))
    # Атомарное условное списание исключает двойной расход одного баланса.
    result = await session.execute(
        update(User).where(User.telegram_id == user_id, User.credits >= amount)
        .values(credits=User.credits - amount).execution_options(synchronize_session=False)
    )
    await session.refresh(user)
    if not result.rowcount:
        raise InsufficientCredits(needed=amount, balance=Decimal(user.credits))
    session.add(CreditTransaction(user_id=user_id, delta=-amount, balance_after=user.credits,
                                  kind=TxKind.RESERVE.value, reason=reason[:255], created_at=datetime.utcnow()))
    await session.flush()
    return amount


async def refund(
    session: "AsyncSession",
    user_id: int,
    amount: Decimal,
    reason: str = "возврат резерва",
) -> Decimal:
    """Возвращает резерв (ошибка провайдера, неиспользованная часть)."""
    amount = Decimal(amount)
    if amount <= 0:
        return Decimal("0")
    user = await session.get(User, user_id)
    if user is None:
        return Decimal("0")
    await _add_tx(session, user, amount, TxKind.REFUND.value, reason)
    return amount


async def settle(
    session: "AsyncSession",
    user_id: int,
    reserved: Decimal,
    actual: Decimal,
    reason: str = "фактическое списание",
) -> Decimal:
    """Списание по факту: возвращает разницу резерва.

    Если фактические расходы превысили резерв — досписывает
    остаток, но не допускает отрицательного баланса.
    """
    reserved, actual = Decimal(reserved), Decimal(actual)
    if actual < reserved:
        await refund(session, user_id, reserved - actual, f"{reason} (излишек резерва)")
        return actual
    if actual > reserved:
        extra = actual - reserved
        user = await session.get(User, user_id)
        if user is None:
            return reserved
        available = max(Decimal("0"), Decimal(user.credits))
        extra = min(extra, available)  # не уходим в минус
        if extra > 0:
            await _add_tx(session, user, -extra, TxKind.SPEND.value, reason)
        return reserved + extra
    return actual


async def charge(
    session: "AsyncSession",
    user_id: int,
    amount: Decimal,
    reason: str,
) -> Decimal:
    """Прямое списание (ручные операции администратора)."""
    amount = Decimal(amount)
    if amount <= 0:
        return Decimal("0")
    user = await session.get(User, user_id)
    if user is None:
        raise InsufficientCredits(needed=amount, balance=Decimal("0"))
    await _add_tx(session, user, -amount, TxKind.SPEND.value, reason)
    return amount


async def history(
    session: "AsyncSession", user_id: int, limit: int = 10
) -> list[CreditTransaction]:
    stmt = (
        select(CreditTransaction)
        .where(CreditTransaction.user_id == user_id)
        .order_by(CreditTransaction.created_at.desc())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars())


def estimate_credits(
    tokens_in: int, tokens_out: int, price_in: Decimal, price_out: Decimal,
    settings: Optional[Settings] = None,
) -> Decimal:
    """Оценка стоимости запроса в NC по тарифам модели."""
    settings = settings or get_settings()
    if price_in <= 0 and price_out <= 0:
        return Decimal("0")
    usd = (
        Decimal(tokens_in) * Decimal(price_in) / Decimal("1000000")
        + Decimal(tokens_out) * Decimal(price_out) / Decimal("1000000")
    )
    return settings.credits_for_usd(usd)
