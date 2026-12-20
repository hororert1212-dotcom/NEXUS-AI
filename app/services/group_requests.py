"""Сигналы отмены групповых запросов в текущем процессе бота."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager

_active: dict[int, set[asyncio.Event]] = {}


@contextmanager
def track(chat_id: int):
    """Регистрируем и ожидающие замок, и выполняемые запросы."""
    event = asyncio.Event()
    _active.setdefault(chat_id, set()).add(event)
    try:
        yield event
    finally:
        events = _active.get(chat_id)
        if events is not None:
            events.discard(event)
            if not events:
                _active.pop(chat_id, None)


def cancel_chat(chat_id: int) -> int:
    """Остановить только текущие запросы группы, не блокируя будущие."""
    pending = [event for event in _active.get(chat_id, ()) if not event.is_set()]
    for event in pending:
        event.set()
    return len(pending)


_clearing: set[int] = set()


def is_clearing(chat_id: int) -> bool:
    return chat_id in _clearing


def begin_clear(chat_id: int) -> bool:
    """Без ожидания: очистка только после всех завершённых запросов группы."""
    if chat_id in _clearing or _active.get(chat_id):
        return False
    _clearing.add(chat_id)
    return True


def end_clear(chat_id: int) -> None:
    _clearing.discard(chat_id)
