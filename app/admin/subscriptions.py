"""Статистика и управление подписками."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.config import Settings
from app.core.permissions import Permission
from app.database.models import User
from app.keyboards.admin import back_to_dashboard, subs_stats_kb
from app.admin.common import admin_edit, ensure_admin

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

router = Router(name="admin_subscriptions")

PERIODS = {
    "day": ("сегодня", timedelta(days=1)),
    "week": ("неделю", timedelta(days=7)),
    "month": ("месяц", timedelta(days=30)),
    "all": ("всё время", None),
}


async def _stats_text(
    session: "AsyncSession", period: str = "all"
) -> str:
    from app.database.repositories import payments as payments_repo
    from app.database.repositories import users as users_repo

    label, delta = PERIODS.get(period, PERIODS["all"])
    since = datetime.utcnow() - delta if delta else None

    stats = await payments_repo.subscription_stats(session, since=since)
    total_users = await users_repo.count_users(session)
    by_plan = {
        plan: await users_repo.count_users(session, plan=plan)
        for plan in ("free", "trial", "premium", "pro")
    }
    active = stats["active_by_plan"]
    purchases = stats["purchases_by_plan"]

    # Конверсии
    trial_purchases = purchases.get("trial", 0)
    paid_purchases = (
        purchases.get("premium", 0) + purchases.get("pro", 0)
    )
    free_to_trial = (
        round(trial_purchases / total_users * 100, 1) if total_users else 0
    )
    trial_to_paid = (
        round(paid_purchases / trial_purchases * 100, 1) if trial_purchases else 0
    )

    lines = [
        f"💎 <b>Статистика подписок ({label})</b>",
        "",
        f"Всего пользователей: {total_users}",
        "По тарифам: "
        + ", ".join(f"{p.upper()}={c}" for p, c in by_plan.items()),
        "",
        "<b>Активные подписки</b>",
        + [
            f"• {plan.upper()}: {cnt}"
            for plan, cnt in sorted(active.items())
        ],
        "",
        f"Оплаченных покупок: {sum(purchases.values())} "
        f"(TRIAL={trial_purchases}, PREMIUM={purchases.get('premium', 0)}, "
        f"PRO={purchases.get('pro', 0)})",
        f"Уникальных покупателей: {stats['unique_buyers']}",
        f"Ручных выдач: {stats['manual_grants']} (не считаются покупками)",
        f"Истёкших: {stats['expired']} · Продлений: {stats['renewals']}",
        f"Заканчиваются сегодня: {stats['expiring_today']}",
        "",
        "<b>Конверсия</b>",
        f"FREE → TRIAL: {free_to_trial}%",
        f"TRIAL → платная: {trial_to_paid}%",
    ]
    # Список подписок с окончанием сегодня
    return "\n".join(lines) + "\n"


@router.callback_query(F.data.startswith("a:subs"))
async def cb_subs(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_SUBS) is None:
        return
    parts = callback.data.split(":")
    period = parts[2] if len(parts) > 2 and parts[2] in PERIODS else "all"
    text = await _stats_text(session, period)
    await admin_edit(callback, text, subs_stats_kb())
