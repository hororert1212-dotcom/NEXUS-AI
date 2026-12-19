"""Настройка логирования с защитой от утечки секретов.

Все сообщения логов проходят через фильтр редактирования: токены,
API-ключи и пароли маскируются до записи.
"""

from __future__ import annotations

import logging
import re
import sys
from typing import Iterable

# Паттерны секретов: заменяются на «***»
_SECRET_PATTERNS: list[tuple[re.Pattern, str]] = [
    # Токен Telegram Bot API: 123456789:AA...
    (re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{25,}\b"), "***TG_TOKEN***"),
    # Ключи вида sk-..., xai-..., hf_...
    (re.compile(r"\b(?:sk|xai|key|hf|gw)-[A-Za-z0-9_-]{16,}\b"), "***API_KEY***"),
    # Явные упоминания api_key/token/secret: значение (в т.ч. в кавычках)
    (
        re.compile(
            r"(?i)\b(api[_-]?key|access[_-]?token|authorization|secret|password)"
            r"(\s*[:=]\s*)([\"']?)[^\s,;\"']{6,}"
        ),
        r"\1\2\3***",
    ),
    # Bearer <token>
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{8,}"), "Bearer ***"),
]


def redact(text: str) -> str:
    """Маскирует секреты в тексте."""
    if not text:
        return text
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class SecretRedactFilter(logging.Filter):
    """Фильтр логов: убирает секреты из сообщений и аргументов."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - защита от битых форматирований
            message = str(record.msg)
        record.msg = redact(message)
        record.args = ()
        return True


def setup_logging(level: str = "INFO") -> None:
    """Настраивает корневой логгер приложения."""
    root = logging.getLogger()
    root.setLevel(level.upper())

    # Убираем дубли при повторном вызове (перезапуск, тесты)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    handler.addFilter(SecretRedactFilter())
    root.addHandler(handler)

    # Тихие библиотеки
    logging.getLogger("aiogram").setLevel(logging.INFO)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """Возвращает логгер с установленным фильтром редактирования."""
    logger = logging.getLogger(name)
    if not any(isinstance(f, SecretRedactFilter) for f in logger.filters):
        logger.addFilter(SecretRedactFilter())
    return logger


def attach_filters(loggers: Iterable[str]) -> None:
    """Применяет фильтр редактирования к указанным логгерам."""
    for name in loggers:
        get_logger(name)
