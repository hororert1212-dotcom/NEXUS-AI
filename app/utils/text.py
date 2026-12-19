"""Работа с текстом: разбиение длинных сообщений, очистка разметки."""

from __future__ import annotations

import re
from typing import List

TELEGRAM_LIMIT = 4096

# Небезопасные последовательности для HTML parse_mode
_HTML_UNSAFE = re.compile(r"<(?!/?(b|i|u|code|pre|a|s|tg-spoiler|blockquote)\b)[^>]*>")


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> List[str]:
    """Разбивает длинный текст на части ≤ limit.

    Сохраняет целостность блоков кода там, где это возможно.
    """
    text = text or ""
    if len(text) <= limit:
        return [text] if text else []

    parts: List[str] = []
    # Сначала режем по абзацам/строкам
    lines = text.split("\n")
    current = ""
    for line in lines:
        # Строка сама длиннее лимита — режем принудительно
        while len(line) > limit:
            if current:
                parts.append(current)
                current = ""
            parts.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                parts.append(current)
            current = line
    if current:
        parts.append(current)
    return [p for p in parts if p != ""]


def sanitize_for_html(text: str) -> str:
    """Экранирует потенциально опасную разметку (не ломает <b> и <code>)."""
    return _HTML_UNSAFE.sub("", text or "")


def strip_markdown_for_plain(text: str) -> str:
    """Лёгкая чистка Markdown для plain-text отправки."""
    text = text or ""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"`{1,3}(.+?)`{1,3}", r"\1", text, flags=re.DOTALL)
    return text


def truncate(text: str, limit: int = 500, suffix: str = "…") -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[: limit - len(suffix)] + suffix
