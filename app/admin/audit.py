"""📜 Журнал действий администраторов."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.config import Settings
from app.core.permissions import Permission
from app.database.models import User
from app.keyboards.admin import back_to_dashboard
from app.admin.common import admin_edit, ensure_admin, page_total

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

router = Router(name="admin_audit")

PAGE_SIZE = 10


@router.callback_query(F.data.startswith("a:logs"))
async def cb_logs(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.VIEW_LOGS) is None:
        return
    from app.database.repositories import stats as stats_repo

    parts = callback.data.split(":")
    page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0

    # Загружаем с запасом для постраничности
    entries = await stats_repo.list_actions(session, offset=0, limit=500)
    total = len(entries)
    total_pages = page_total(total, PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = entries[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]

    lines = [f"📜 <b>Журнал действий</b> · {total} записей\n"]
    if not chunk:
        lines.append("Записей нет.")
    for e in chunk:
        when = e.created_at.strftime("%d.%m %H:%M")
        who = f"{e.actor_id}({e.actor_role})" if e.actor_id else "система"
        target = f" {e.target_type}:{e.target_id}" if e.target_type else ""
        details = f" — {e.details}" if e.details else ""
        lines.append(
            f"<code>{when}</code> {who} · <b>{e.action}</b>{target}{details}"
        )

    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"a:logs:{page - 1}"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"a:logs:{page + 1}"))
    nav.append(InlineKeyboardButton(text="⬅️ К панели", callback_data="a:dash"))
    markup = InlineKeyboardMarkup(inline_keyboard=[nav])
    await admin_edit(callback, "\n".join(lines), markup)
