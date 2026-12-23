"""Главное меню пользователя."""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.core.permissions import Permission, has_permission
from app.database.models import User


def main_menu(user: User, settings, trial_available: bool = False, lang: str = 'ru') -> InlineKeyboardMarkup:
    from app.services.interface_language import MENU
    labels = MENU.get(lang, MENU['ru'])
    b = InlineKeyboardBuilder()
    for label, target in zip(labels, ('m:chat', 'm:generate', 'm:photo', 'm:docs', 'm:history', 'm:account', 's:buy_credits', 's:promo', 'm:support', 'm:settings')):
        b.button(text=label, callback_data=target)
    b.button(text={'ru': '🎭 Персонажи', 'en': '🎭 Characters', 'kk': '🎭 Кейіпкерлер'}.get(lang, '🎭 Персонажи'), callback_data='p:home')
    if has_permission(user, settings, Permission.VIEW_ADMIN):
        b.button(text=labels[10], callback_data='a:dash')
    # Главный сценарий выделен, остальные кнопки сгруппированы парами.
    b.adjust(1, 2, 2, 2, 2, 1, 1)
    return b.as_markup()
