"""Общие помощники административной панели."""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup

from app.config import Settings
from app.core.permissions import (
    Permission,
    PermissionDenied,
    Role,
    effective_role,
    require,
)
from app.database.models import User

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession


async def ensure_admin(
    callback: CallbackQuery,
    user: User,
    settings: Settings,
    permission: Permission,
) -> Optional[Role]:
    """Серверная проверка прав для административного действия."""
    try:
        return require(user, settings, permission)
    except PermissionDenied:
        try:
            await callback.answer("⛔ Нет прав для этого действия", show_alert=True)
        except Exception:  # noqa: BLE001
            pass
        return None


async def admin_edit(
    callback: CallbackQuery,
    text: str,
    markup: Optional[InlineKeyboardMarkup] = None,
    parse_html: bool = True,
) -> None:
    """Редактирование сообщения админ-панели с безопасным фолбэком."""
    mode = "HTML" if parse_html else None
    try:
        await callback.message.edit_text(text, reply_markup=markup, parse_mode=mode)
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc).lower():
            try:
                await callback.message.edit_text(text, reply_markup=markup, parse_mode=None)
            except TelegramBadRequest as retry:
                if "not modified" not in str(retry).lower():
                    await callback.message.answer(text, reply_markup=markup, parse_mode=None)
    try:
        await callback.answer()
    except TelegramBadRequest as exc:
        if not any(x in str(exc).lower() for x in ("query is too old", "query id is invalid")):
            raise



def parse_page(data: str, prefix_parts: int) -> int:
    """Извлекает номер страницы из callback_data вида a:users:3."""
    parts = data.split(":")
    try:
        return int(parts[prefix_parts])
    except (IndexError, ValueError):
        return 0


def page_total(total: int, page_size: int) -> int:
    return max(1, (total + page_size - 1) // page_size)


async def log_action(
    session: "AsyncSession",
    actor: User,
    settings: Settings,
    action: str,
    target_type: Optional[str] = None,
    target_id: Optional[str] = None,
    details: Optional[str] = None,
) -> None:
    """Запись в журнал действий (для всех административных операций)."""
    from app.database.repositories import stats as stats_repo
    from app.core.permissions import effective_role as _eff

    role = _eff(actor, settings)
    await stats_repo.log_action(
        session,
        actor_id=actor.telegram_id,
        actor_role=role.value,
        action=action,
        target_type=target_type,
        target_id=target_id,
        details=details,
    )
