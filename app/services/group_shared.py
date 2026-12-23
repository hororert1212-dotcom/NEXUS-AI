"""Явный временный диалог двух участников; отдельные личные контексты не читаются."""
from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass, field
from contextlib import asynccontextmanager

from app.ai.history import SYSTEM_PROMPT
from app.ai.providers.base import ChatMessage

DURATION = 300
INVITE_DURATION = 300
MAX_SESSIONS = 2048
MAX_TURNS = 6
MAX_CONTEXT_BYTES = 6000
MAX_PIECE_BYTES = 1600


@dataclass
class SharedSession:
    chat_id: int
    token: str
    initiator: int
    expires: float
    second: int | None = None
    confirmed: bool = False
    turns: list[tuple[int, str, str]] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_sessions: dict[str, SharedSession] = {}
_members: dict[tuple[int, int], str] = {}
_inflight: dict[str, SharedSession] = {}


def _remove(item: SharedSession) -> None:
    _sessions.pop(item.token, None)
    for user_id in (item.initiator, item.second):
        if user_id is not None and _members.get((item.chat_id, user_id)) == item.token:
            _members.pop((item.chat_id, user_id), None)
    item.turns.clear()


def get(token: str) -> SharedSession | None:
    item = _sessions.get(token)
    if item and item.expires <= time.monotonic():
        _remove(item)
        return None
    return item


def active(chat_id: int, user_id: int) -> SharedSession | None:
    item = get(_members.get((chat_id, user_id), ''))
    return item if item and item.second is not None else None


def create(chat_id: int, user_id: int) -> SharedSession:
    for token in list(_sessions):
        get(token)
    if (chat_id, user_id) in _members:
        raise ValueError('У вас уже есть приглашение или общий диалог в этой группе.')
    if len(_sessions) >= MAX_SESSIONS:
        raise ValueError('Слишком много диалогов. Попробуйте позже.')
    token = secrets.token_urlsafe(12)
    item = SharedSession(chat_id, token, user_id, time.monotonic() + INVITE_DURATION)
    _sessions[token] = item
    _members[(chat_id, user_id)] = token
    return item


def join(token: str, chat_id: int, user_id: int) -> SharedSession:
    item = get(token)
    if not item or item.chat_id != chat_id:
        raise ValueError('Приглашение истекло или относится к другой группе.')
    if not item.confirmed:
        raise ValueError('Автор ещё не подтвердил согласие.')
    if item.initiator == user_id:
        raise ValueError('Пригласите второго участника.')
    if item.second is not None:
        raise ValueError('В этом диалоге уже два участника.')
    if (chat_id, user_id) in _members:
        raise ValueError('У вас уже есть приглашение или общий диалог в этой группе.')
    item.second = user_id
    item.expires = time.monotonic() + DURATION
    _members[(chat_id, user_id)] = token
    return item


def leave(token: str, chat_id: int, user_id: int) -> bool:
    item = get(token)
    if not item or item.chat_id != chat_id or user_id not in (item.initiator, item.second):
        return False
    _remove(item)
    return True


@asynccontextmanager
async def hold(item: SharedSession):
    async with item.lock:
        _inflight[item.token] = item
        try:
            yield
        finally:
            _inflight.pop(item.token, None)


def has_inflight_for_user(user_id: int) -> bool:
    # Уже завершённый сеанс остаётся здесь до конца отправленного запроса.
    return any(user_id in (item.initiator, item.second) for item in _inflight.values())


def end_for_user(user_id: int) -> None:
    for key, token in list(_members.items()):
        if key[1] == user_id:
            item = get(token)
            if item:
                _remove(item)


def end_for_group(chat_id: int, user_id: int | None = None) -> None:
    for item in list(_sessions.values()):
        if item.chat_id == chat_id and (user_id is None or user_id in (item.initiator, item.second)):
            _remove(item)


def _clip(text: str, limit: int) -> str:
    return text.encode('utf-8')[:limit].decode('utf-8', errors='ignore')


def add_turn(item: SharedSession, user_id: int, question: str, answer: str) -> None:
    if active(item.chat_id, user_id) is not item:
        return
    item.turns.append((user_id, _clip(question, MAX_PIECE_BYTES), _clip(answer, MAX_PIECE_BYTES)))
    del item.turns[:-MAX_TURNS]


def messages(item: SharedSession, user_id: int, question: str) -> list[ChatMessage]:
    """Последние полные пары ограничены байтами; текущий вопрос не сокращаем."""
    past: list[list[ChatMessage]] = []
    used = 0
    for author, q, a in reversed(item.turns):
        text = f'Участник {author}: {q}'
        cost = len(text.encode('utf-8')) + len(a.encode('utf-8'))
        if used + cost > MAX_CONTEXT_BYTES:
            break
        past.append([ChatMessage(role='user', content=text), ChatMessage(role='assistant', content=a)])
        used += cost
    result = [ChatMessage(role='system', content=SYSTEM_PROMPT)]
    for pair in reversed(past):
        result.extend(pair)
    result.append(ChatMessage(role='user', content=f'Участник {user_id}: {question}'))
    return result
