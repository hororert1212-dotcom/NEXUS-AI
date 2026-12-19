"""Валидация ввода пользователя."""

from __future__ import annotations

import re
from typing import Optional

# Разрешённые символы для промокода
PROMO_RE = re.compile(r"^[A-Za-z0-9_\-]{3,32}$")

# Ограничения текстовых полей
MAX_TICKET_DESC = 3000
MAX_BROADCAST_TEXT = 4000
MAX_QUESTION = 1500


def clean_text(text: str, max_len: int, field: str = "текст") -> str:
    """Обрезает и нормализует текстовое поле."""
    text = (text or "").strip()
    if not text:
        raise ValueError(f"Поле «{field}» не может быть пустым")
    if len(text) > max_len:
        text = text[:max_len]
    return text


def valid_promo(code: str) -> str:
    code = (code or "").strip().upper()
    if not PROMO_RE.match(code):
        raise ValueError("Некорректный формат промокода")
    return code


def valid_rating(value) -> int:
    try:
        rating = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Оценка должна быть числом от 1 до 5") from exc
    if not 1 <= rating <= 5:
        raise ValueError("Оценка должна быть от 1 до 5")
    return rating


def parse_int(value: Optional[str], field: str = "значение") -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Поле «{field}» должно быть целым числом") from exc


def html_safe_username(username: Optional[str]) -> str:
    if not username:
        return "—"
    return f"@{username}"
