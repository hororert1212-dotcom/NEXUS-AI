"""🛡 Раздел «Безопасность»: блокировки, доступы, проверки."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.config import Settings
from app.core.permissions import Permission, effective_role
from app.database.models import User
from app.keyboards.admin import back_to_dashboard, security_kb
from app.admin.common import admin_edit, ensure_admin

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

router = Router(name="admin_security")


async def _security_text(session: "AsyncSession", settings: Settings) -> str:
    from sqlalchemy import func, select

    now = datetime.utcnow()
    blocked = int(
        (
            await session.execute(
                select(func.count(User.telegram_id)).where(
                    User.blocked_until > now
                )
            )
        ).scalar()
        or 0
    )
    admins = list(
        (
            await session.execute(
                select(User).where(User.role.in_(["owner", "admin", "support", "moderator"]))
            )
        ).scalars()
    )
    warned = int(
        (await session.execute(
            select(func.count(User.telegram_id)).where(User.warnings > 0)
        )).scalar()
        or 0
    )

    lines = [
        "🛡 <b>Безопасность</b>",
        "",
        f"🚫 Заблокировано сейчас: {blocked}",
        f"⚠️ С предупреждениями: {warned}",
        "",
        "<b>Сотрудники с доступом:</b>",
    ]
    for u in admins:
        role = effective_role(u, settings)
        lines.append(
            f"• {u.first_name or u.username or u.telegram_id} "
            f"(ID {u.telegram_id}) — {role.value}"
        )
    lines += [
        "",
        "Проверки прав выполняются на сервере при каждом действии.",
        "API-ключи видит только OWNER (реестр API).",
        "Финансы — OWNER и ADMIN.",
        "Личные AI-диалоги пользователей сотрудники поддержки не видят.",
        "",
        "⚙️ .env не публикуется в Git; секреты маскируются в логах.",
    ]
    return "\n".join(lines)


@router.callback_query(F.data == "a:security")
async def cb_security(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.VIEW_ADMIN) is None:
        return
    text = await _security_text(session, settings)
    await admin_edit(callback, text, security_kb())


@router.callback_query(F.data == "a:credits")
async def cb_credits(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    """Раздел AI-кредитов: балансы и быстрый переход к начислению."""
    if await ensure_admin(callback, user, settings, Permission.MANAGE_USERS) is None:
        return
    from sqlalchemy import func, select

    from app.database.models import CreditTransaction
    from app.utils.formatting import format_credits

    from decimal import Decimal

    total = Decimal(
        (await session.execute(select(func.coalesce(func.sum(User.credits), 0)))).scalar()
        or 0
    )
    recent = list(
        (
            await session.execute(
                select(CreditTransaction)
                .order_by(CreditTransaction.created_at.desc())
                .limit(8)
            )
        ).scalars()
    )
    lines = [
        "🪙 <b>AI-кредиты (NC)</b>",
        "",
        f"Всего в обращении: {format_credits(total)} NC",
        f"Курс: 1000 NC = 0.01 USD (настраивается)",
        "",
        "<b>Последние операции:</b>",
    ]
    for tx in recent:
        when = tx.created_at.strftime("%d.%m %H:%M")
        lines.append(
            f"<code>{when}</code> user {tx.user_id}: "
            f"{tx.delta:+g} NC → {format_credits(tx.balance_after)} "
            f"({tx.kind}) {tx.reason or ''}"
        )
    if not recent:
        lines.append("Операций пока нет.")

    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🪙 Начислить пользователю",
                    callback_data="a:usearch",
                )
            ],
            [
                InlineKeyboardButton(
                    text="⬅️ К панели", callback_data="a:dash"
                )
            ],
        ]
    )
    await admin_edit(callback, "\n".join(lines), kb)
