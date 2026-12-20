"""Главное меню пользователя."""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.core.permissions import Permission, has_permission
from app.database.models import User


def main_menu(user: User, settings, trial_available: bool = False) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="💬 Чат", callback_data="m:chat")
    b.button(text="🎨 Генерации", callback_data="m:generate")
    b.button(text="📷 Анализ фото", callback_data="m:photo")
    b.button(text="📄 Документы", callback_data="m:docs")
    b.button(text="📁 История", callback_data="m:history")
    b.button(text="👤 Профиль и подписка", callback_data="m:account")
    b.button(text="🪙 Купить NC", callback_data="s:buy_credits")
    b.button(text="🎟 Ввести промокод", callback_data="s:promo")
    b.button(text="🛟 Поддержка", callback_data="m:support")
    b.button(text="⚙️ Настройки", callback_data="m:settings")
    if has_permission(user, settings, Permission.VIEW_ADMIN):
        b.button(text="👑 Панель управления", callback_data="a:dash")
    # Главный сценарий выделен, остальные кнопки сгруппированы парами.
    b.adjust(1, 2, 2, 2, 2, 1, 1)
    return b.as_markup()
