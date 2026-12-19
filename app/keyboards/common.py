"""Общие помощники для сборки клавиатур."""

from __future__ import annotations

from typing import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder


def build(rows: Sequence[Sequence[tuple[str, str]]]) -> InlineKeyboardMarkup:
    """Собирает клавиатуру из кортежей (текст, callback_data)."""
    builder = InlineKeyboardBuilder()
    for row in rows:
        for text, data in row:
            builder.button(text=text, callback_data=data)
    builder.adjust(*[len(r) for r in rows]) if rows else None
    return builder.as_markup()


def btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def back(data: str = "m:menu") -> InlineKeyboardButton:
    return InlineKeyboardButton(text="⬅️ Назад", callback_data=data)


def home() -> InlineKeyboardButton:
    return InlineKeyboardButton(text="🏠 Главное меню", callback_data="m:menu")
