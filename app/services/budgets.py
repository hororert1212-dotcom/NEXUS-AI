"""Бюджеты расходов и уведомления владельца о порогах.

При достижении бюджета платные операции отключаются (запросы НЕ
переключаются на другой платный ключ). Уведомления на 50/80/100%.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Optional

from sqlalchemy import func, select

from app.config import Settings, get_settings
from app.database.models import AlertLog, RequestStat, Setting

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession


class BudgetExceeded(Exception):
    """Достигнут бюджет — платные операции приостановлены."""

    def __init__(self, level: str, period: str):
        self.level = level
        self.period = period
        super().__init__(f"Достигнут бюджет ({level}, {period})")


def utcnow() -> datetime:
    return datetime.utcnow()


async def _get_setting(session: "AsyncSession", key: str, default: str) -> str:
    row = await session.get(Setting, key)
    return row.value if row is not None else default


async def get_budgets(session: "AsyncSession") -> dict[str, Decimal]:
    """Текущие бюджеты (настройки БД с откатом на окружение)."""
    settings = get_settings()
    return {
        "daily": Decimal(
            await _get_setting(session, "budget_daily_usd", str(settings.budget_daily_usd))
        ),
        "monthly": Decimal(
            await _get_setting(
                session, "budget_monthly_usd", str(settings.budget_monthly_usd)
            )
        ),
        "trial_pool": Decimal(
            await _get_setting(
                session, "budget_trial_pool_usd", str(settings.budget_trial_pool_usd)
            )
        ),
    }


async def spend_since(session: "AsyncSession", since: datetime) -> Decimal:
    stmt = select(func.coalesce(func.sum(RequestStat.cost_usd), 0)).where(
        RequestStat.created_at >= since
    )
    return Decimal((await session.execute(stmt)).scalar() or 0)


async def daily_spend(session: "AsyncSession", now: Optional[datetime] = None) -> Decimal:
    now = now or utcnow()
    midnight = datetime.combine(now.date(), time(0, 0))
    return await spend_since(session, midnight)


async def monthly_spend(session: "AsyncSession", now: Optional[datetime] = None) -> Decimal:
    now = now or utcnow()
    month_start = datetime(now.year, now.month, 1)
    return await spend_since(session, month_start)


async def trial_pool_spend(session: "AsyncSession") -> Decimal:
    stmt = select(func.coalesce(func.sum(RequestStat.cost_usd), 0)).where(
        RequestStat.plan_at == "trial"
    )
    return Decimal((await session.execute(stmt)).scalar() or 0)


async def ensure_can_spend(
    session: "AsyncSession",
    plan_at: str,
    settings: Optional[Settings] = None,
) -> None:
    """Проверка бюджетов перед платной операцией."""
    settings = settings or get_settings()
    paid_plans = {"trial", "premium", "pro", "owner"}
    if plan_at not in paid_plans:
        return  # бесплатные операции не трогаем
    budgets = await get_budgets(session)
    if await daily_spend(session) >= budgets["daily"]:
        raise BudgetExceeded("daily", "сутки")
    if await monthly_spend(session) >= budgets["monthly"]:
        raise BudgetExceeded("monthly", "месяц")
    if plan_at == "trial" and await trial_pool_spend(session) >= budgets["trial_pool"]:
        raise BudgetExceeded("trial_pool", "пробные подписки")


async def _alerted_recently(
    session: "AsyncSession", key: str, window: timedelta
) -> bool:
    since = utcnow() - window
    stmt = select(AlertLog.id).where(
        AlertLog.key == key, AlertLog.sent_at >= since
    ).limit(1)
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def record_alert(session: "AsyncSession", key: str) -> None:
    session.add(AlertLog(key=key, sent_at=utcnow()))
    await session.flush()


def _level(pct: float) -> Optional[str]:
    if pct >= 100:
        return "100%"
    if pct >= 80:
        return "80%"
    if pct >= 50:
        return "50%"
    return None


async def check_budget_alerts(
    session: "AsyncSession", bot, settings: Optional[Settings] = None
) -> list[str]:
    """Проверяет пороги бюджетов и шлёт уведомления владельцу (без дублей)."""
    settings = settings or get_settings()
    budgets = await get_budgets(session)
    sent: list[str] = []
    checks = [
        ("daily", "дневной", await daily_spend(session), budgets["daily"]),
        ("monthly", "месячный", await monthly_spend(session), budgets["monthly"]),
        ("trial_pool", "пробных подписок", await trial_pool_spend(session), budgets["trial_pool"]),
    ]
    for key, label, spent, budget in checks:
        if budget <= 0:
            continue
        pct = float(spent / budget * 100)
        level = _level(pct)
        if level is None:
            continue
        dedup_key = f"budget:{key}:{level}"
        # Для 100% уведомляем один раз в сутки, для 50/80% — один раз за период
        window = timedelta(days=1) if level == "100%" else timedelta(hours=12)
        if await _alerted_recently(session, dedup_key, window):
            continue
        text = (
            f"⚠️ Бюджет ({label}): {pct:.0f}% из {budget} USD\n"
            f"Потрачено: {spent:.4f} USD"
        )
        try:
            await bot.send_message(settings.notify_target, text)
            await record_alert(session, dedup_key)
            sent.append(dedup_key)
        except Exception:  # noqa: BLE001 - не роняем планировщик
            pass
    await session.commit()
    return sent
