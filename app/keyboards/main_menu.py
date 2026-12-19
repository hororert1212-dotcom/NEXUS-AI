"""Главное меню пользователя."""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.core.permissions import Permission, has_permission
from app.database.models import User


def main_menu(user: User, settings, trial_available: bool = False) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="💬 Общение", callback_data="m:chat")
    b.button(text="🤖 Нейросети", callback_data="m:models")
    b.button(text="📷 Анализ фото", callback_data="m:photo")
    b.button(text="📄 Документы", callback_data="m:docs")
    b.button(text="🎨 Фото", callback_data="m:gen_photo")
    b.button(text="🎬 Видео", callback_data="m:video")
    b.button(text="🎵 Музыка", callback_data="m:music")
    b.button(text="🔊 Звуки", callback_data="m:sounds")
    b.button(text="🧊 3D-модели", callback_data="m:s3d")
    b.button(text="🎙 Голос", callback_data="m:voice")
    b.button(text="📁 История", callback_data="m:history")
    b.button(text="👤 Профиль", callback_data="m:profile")
    b.button(text="💎 Подписки", callback_data="m:subs")
    b.button(text="⚡ Лимиты", callback_data="m:limits")
    if trial_available:
        b.button(text="🎁 7 дней всего за 9 ⭐", callback_data="m:trial")
    b.button(text="🛟 Поддержка", callback_data="m:support")
    b.button(text="⚙️ Настройки", callback_data="m:settings")
    if has_permission(user, settings, Permission.VIEW_ADMIN):
        b.button(text="👑 Панель управления", callback_data="a:dash")
    # по 2 в ряд
    b.adjust(2, 2, 2, 2, 2, 2, 1, 2, 2, 2, 2)
    return b.as_markup()
