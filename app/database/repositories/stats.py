"""Репозиторий статистики запросов и журнала действий."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Optional

from sqlalchemy import func, select

from app.database.models import ActionLog, RequestStat

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession


async def record_request(
    session: "AsyncSession",
    *,
    user_id: Optional[int],
    model_slug: Optional[str],
    provider_id: Optional[int],
    kind: str,
    status: str,
    latency_ms: Optional[float],
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_usd: Decimal = Decimal("0"),
    credits: Decimal = Decimal("0"),
    plan_at: Optional[str] = None,
    error_kind: Optional[str] = None,
) -> RequestStat:
    stat = RequestStat(
        user_id=user_id,
        model_slug=model_slug,
        provider_id=provider_id,
        kind=kind,
        status=status,
        latency_ms=latency_ms,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_usd,
        credits=credits,
        plan_at=plan_at,
        error_kind=error_kind,
        created_at=datetime.utcnow(),
    )
    session.add(stat)
    await session.flush()
    return stat


async def requests_summary(
    session: "AsyncSession", since: Optional[datetime] = None
) -> dict:
    """Агрегаты для мониторинга: количество, ошибки, средняя задержка."""
    stmt = select(
        func.count(RequestStat.id),
        func.coalesce(func.sum(func.cast(RequestStat.status == "ok", Integer_())), 0),
        func.avg(RequestStat.latency_ms),
        func.coalesce(func.sum(RequestStat.cost_usd), 0),
        func.coalesce(func.sum(RequestStat.credits), 0),
        func.coalesce(func.sum(RequestStat.tokens_in), 0),
        func.coalesce(func.sum(RequestStat.tokens_out), 0),
    )
    if since is not None:
        stmt = stmt.where(RequestStat.created_at >= since)
    total, ok, avg_latency, cost, credits, tin, tout = (
        await session.execute(stmt)
    ).one()
    total = int(total or 0)
    ok = int(ok or 0)
    return {
        "total": total,
        "ok": ok,
        "errors": total - ok,
        "success_rate": (ok / total * 100) if total else None,
        "avg_latency_ms": float(avg_latency) if avg_latency is not None else None,
        "cost_usd": Decimal(cost or 0),
        "credits": Decimal(credits or 0),
        "tokens_in": int(tin or 0),
        "tokens_out": int(tout or 0),
    }


async def latency_percentiles(
    session: "AsyncSession", since: Optional[datetime] = None, sample: int = 2000
) -> dict:
    """Медиана и P95 по задержке (Python-расчёт по выборке)."""
    stmt = select(RequestStat.latency_ms).where(
        RequestStat.latency_ms.is_not(None), RequestStat.status == "ok"
    )
    if since is not None:
        stmt = stmt.where(RequestStat.created_at >= since)
    stmt = stmt.order_by(RequestStat.id.desc()).limit(sample)
    values = sorted(float(v) for v in (await session.execute(stmt)).scalars())
    if not values:
        return {"median_ms": None, "p95_ms": None, "samples": 0}

    def pct(p: float) -> float:
        idx = min(len(values) - 1, int(round(p * (len(values) - 1))))
        return values[idx]

    return {"median_ms": pct(0.5), "p95_ms": pct(0.95), "samples": len(values)}


async def spend_since(
    session: "AsyncSession", since: datetime, provider_id: Optional[int] = None
) -> Decimal:
    stmt = select(func.coalesce(func.sum(RequestStat.cost_usd), 0)).where(
        RequestStat.created_at >= since
    )
    if provider_id is not None:
        stmt = stmt.where(RequestStat.provider_id == provider_id)
    return Decimal((await session.execute(stmt)).scalar() or 0)


async def spend_by_model(
    session: "AsyncSession", since: Optional[datetime] = None
) -> dict[str, Decimal]:
    stmt = select(
        RequestStat.model_slug, func.coalesce(func.sum(RequestStat.cost_usd), 0)
    ).group_by(RequestStat.model_slug)
    if since is not None:
        stmt = stmt.where(RequestStat.created_at >= since)
    return {slug: Decimal(v) for slug, v in (await session.execute(stmt)).all() if slug}


async def per_user_spend(
    session: "AsyncSession", since: Optional[datetime] = None, limit: int = 20
) -> list[tuple[int, Decimal]]:
    stmt = (
        select(RequestStat.user_id, func.sum(RequestStat.cost_usd))
        .where(RequestStat.user_id.is_not(None))
        .group_by(RequestStat.user_id)
        .order_by(func.sum(RequestStat.cost_usd).desc())
        .limit(limit)
    )
    if since is not None:
        stmt = stmt.where(RequestStat.created_at >= since)
    return [(int(uid), Decimal(v)) for uid, v in (await session.execute(stmt)).all()]


async def daily_request_counts(
    session: "AsyncSession", days: int = 7
) -> list[tuple[str, int]]:
    since = datetime.utcnow() - timedelta(days=days)
    day = func.strftime("%Y-%m-%d", RequestStat.created_at)
    stmt = (
        select(day, func.count(RequestStat.id))
        .where(RequestStat.created_at >= since)
        .group_by(day)
        .order_by(day)
    )
    return [(str(d), int(c)) for d, c in (await session.execute(stmt)).all()]


# --- Журнал действий ---


async def log_action(
    session: "AsyncSession",
    actor_id: Optional[int],
    actor_role: Optional[str],
    action: str,
    target_type: Optional[str] = None,
    target_id: Optional[str] = None,
    details: Optional[str] = None,
) -> ActionLog:
    entry = ActionLog(
        actor_id=actor_id,
        actor_role=actor_role,
        action=action,
        target_type=target_type,
        target_id=target_id,
        details=details,
        created_at=datetime.utcnow(),
    )
    session.add(entry)
    await session.flush()
    return entry


async def list_actions(
    session: "AsyncSession", offset: int = 0, limit: int = 10
) -> list[ActionLog]:
    stmt = (
        select(ActionLog)
        .order_by(ActionLog.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars())


# Локальный alias для cast в запросах SQLite
from sqlalchemy import Integer as Integer_  # noqa: E402
