"""Форматирование данных для интерфейса (на русском)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from app.database.models import Plan

PLAN_LABELS: dict[str, str] = {
    "free": "FREE",
    "trial": "TRIAL",
    "premium": "PREMIUM",
    "pro": "PRO",
    "owner": "OWNER",
}

PLAN_EMOJI: dict[str, str] = {
    "free": "🆓",
    "trial": "🎁",
    "premium": "💎",
    "pro": "👑",
    "owner": "👑",
}


def plan_label(plan: str | Plan) -> str:
    value = plan.value if isinstance(plan, Plan) else str(plan)
    return PLAN_LABELS.get(value, value.upper())


def plan_emoji(plan: str | Plan) -> str:
    value = plan.value if isinstance(plan, Plan) else str(plan)
    return PLAN_EMOJI.get(value, "•")


def format_credits(value: Decimal | int | float | str) -> str:
    try:
        dec = Decimal(str(value))
    except Exception:  # noqa: BLE001
        return str(value)
    if dec == dec.to_integral_value():
        return f"{int(dec):,}".replace(",", " ")
    return f"{dec:.1f}"


def format_datetime(dt: Optional[datetime], template: str = "%d.%m.%Y %H:%M") -> str:
    if dt is None:
        return "—"
    return dt.strftime(template)


def format_duration(delta_total_s: float) -> str:
    if delta_total_s <= 0:
        return "—"
    days, rem = divmod(int(delta_total_s), 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    parts = []
    if days:
        parts.append(f"{days} д")
    if hours:
        parts.append(f"{hours} ч")
    if minutes and not days:
        parts.append(f"{minutes} мин")
    return " ".join(parts) or "меньше минуты"


def percent_bar(used: int, limit: int, width: int = 10) -> str:
    """Текстовый прогресс-бар: [████░░░░░░] 40%"""
    if limit <= 0:
        return "∞"
    pct = min(100, int(used / limit * 100))
    filled = round(pct / 100 * width)
    return f"[{'█' * filled}{'░' * (width - filled)}] {pct}%"


def escape_html(text: str) -> str:
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
