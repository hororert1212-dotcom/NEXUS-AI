"""Финансовая аналитика: Stars, расходы API, себестоимость."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.types import BufferedInputFile, CallbackQuery

from app.config import Settings
from app.core.permissions import Permission
from app.database.models import User
from app.keyboards.admin import back_to_dashboard, finance_kb
from app.admin.common import admin_edit, ensure_admin, log_action

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

router = Router(name="admin_finance")

PERIODS = {
    "day": ("сегодня", timedelta(days=1)),
    "week": ("неделю", timedelta(days=7)),
    "month": ("месяц", timedelta(days=30)),
    "all": ("всё время", None),
}


async def _finance_text(
    session: "AsyncSession", settings: Settings, period: str = "month"
) -> str:
    from app.database.repositories import payments as payments_repo
    from app.database.repositories import stats as stats_repo

    label, delta = PERIODS.get(period, PERIODS["month"])
    since = datetime.utcnow() - delta if delta else None

    stars = await payments_repo.payments_sum_stars(session, since=since)
    by_plan = await payments_repo.payments_by_plan(session, since=since)

    # Расчётный курс Stars -> USD из настроек
    from app.services.settings_service import get_decimal

    rate = await get_decimal(session, "stars_usd_rate", settings.stars_usd_rate)
    revenue_usd = Decimal(stars) * rate

    api_summary = await stats_repo.requests_summary(session, since=since)
    api_spend = api_summary["cost_usd"]
    credits_spent = api_summary["credits"]

    per_model = await stats_repo.spend_by_model(session, since=since)
    per_user = await stats_repo.per_user_spend(session, since=since, limit=10)

    # Возвраты
    from sqlalchemy import func, select

    from app.database.models import Payment, PaymentStatus

    refunded = int(
        (
            await session.execute(
                select(func.coalesce(func.sum(Payment.amount_stars), 0)).where(
                    Payment.status == PaymentStatus.REFUNDED.value
                )
            )
        ).scalar()
        or 0
    )

    profit = revenue_usd - api_spend
    margin = (profit / revenue_usd * 100) if revenue_usd > 0 else None

    lines = [
        f"💰 <b>Финансы ({label})</b>",
        "",
        "<b>Поступления Telegram Stars</b>",
        f"Получено: {stars} ⭐",
        f"Возвратов: {refunded} ⭐",
        f"Расчётный доход: ${revenue_usd:.2f} (курс {rate} $/⭐ — настраивается)",
        "",
        "По тарифам:",
    ]
    for plan, info in sorted(by_plan.items()):
        lines.append(f"  • {plan.upper()}: {info['count']} покупок / {info['stars']} ⭐")

    lines += [
        "",
        "<b>Расходы API</b>",
        f"Фактически: ${api_spend:.4f}",
        f"Списано кредитов: {credits_spent:g} NC",
        f"Запросов: {api_summary['total']} (ошибок: {api_summary['errors']})",
        "",
        "По моделям:",
    ]
    if per_model:
        for slug, cost in sorted(per_model.items(), key=lambda kv: -kv[1])[:8]:
            lines.append(f"  • {slug}: ${cost:.4f}")
    else:
        lines.append("  • Нет данных")

    lines += ["", "Топ пользователей по расходу API:"]
    if per_user:
        for uid, cost in per_user[:5]:
            lines.append(f"  • {uid}: ${cost:.4f}")
    else:
        lines.append("  • Нет данных")

    lines += [
        "",
        "<b>Рентабельность (расчётная)</b>",
        f"Прибыль: ${profit:.2f}",
        f"Маржинальность: {f'{margin:.1f}%' if margin is not None else 'Нет данных'}",
        "",
        "<i>Внимание: доход от Stars — расчётная оценка, "
        "не подтверждённые поступления.</i>",
    ]
    return "\n".join(lines)


@router.callback_query(F.data.startswith("a:fin"))
async def cb_finance(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.VIEW_FINANCE) is None:
        return
    parts = callback.data.split(":")
    if len(parts) > 2 and parts[2] == "export":
        await _export(callback, session, user, settings)
        return
    period = parts[2] if len(parts) > 2 and parts[2] in PERIODS else "month"
    text = await _finance_text(session, settings, period)
    await admin_edit(callback, text, finance_kb())


async def _export(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    from app.database.repositories import payments as payments_repo
    from app.database.repositories import stats as stats_repo

    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(["section", "key", "value"])

    for period in ("day", "week", "month", "all"):
        _label, delta = PERIODS[period]
        since = datetime.utcnow() - delta if delta else None
        stars = await payments_repo.payments_sum_stars(session, since=since)
        summary = await stats_repo.requests_summary(session, since=since)
        writer.writerow([period, "stars_received", stars])
        writer.writerow([period, "api_cost_usd", str(summary["cost_usd"])])
        writer.writerow([period, "credits_spent", str(summary["credits"])])
        writer.writerow([period, "requests", summary["total"]])
        writer.writerow([period, "errors", summary["errors"]])

    data = buffer.getvalue().encode("utf-8-sig")
    await callback.message.answer_document(
        BufferedInputFile(data, filename="nexus_finance_report.csv"),
        caption="📤 Финансовый отчёт (CSV)",
    )
    await log_action(
        session, user, settings, "finance_export", None, None, None
    )
    await callback.answer()
