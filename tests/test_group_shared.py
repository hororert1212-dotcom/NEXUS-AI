"""Изоляция, согласие и ограничение размера общего контекста."""
import pytest
from app.ai.history import SYSTEM_PROMPT, trim_group_context
from app.ai.providers.base import ChatMessage
from app.services import group_shared as shared


@pytest.fixture(autouse=True)
def clear_sessions():
    shared._sessions.clear()
    shared._members.clear()
    shared._inflight.clear()
    yield
    shared._sessions.clear()
    shared._members.clear()
    shared._inflight.clear()


def test_consent_isolation_expiry_and_capacity(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(shared.time, 'monotonic', lambda: clock[0])
    one = shared.create(-1, 10)
    with pytest.raises(ValueError):
        shared.join(one.token, -1, 20)
    one.confirmed = True
    with pytest.raises(ValueError):
        shared.join(one.token, -2, 20)
    with pytest.raises(ValueError):
        shared.join(one.token, -1, 10)
    shared.join(one.token, -1, 20)
    assert shared.active(-1, 10) is one and shared.active(-1, 20) is one
    assert shared.active(-2, 10) is None and shared.active(-1, 30) is None
    with pytest.raises(ValueError):
        shared.join(one.token, -1, 30)
    assert not shared.leave(one.token, -1, 30)
    shared.add_turn(one, 10, 'секретный запрос', 'ответ')
    shared.end_for_group(-2)
    assert shared.active(-1, 20) is one
    shared.end_for_group(-1, 10)
    assert shared.active(-1, 20) is None and not one.turns
    two = shared.create(-1, 10)
    two.confirmed = True
    shared.join(two.token, -1, 20)
    clock[0] += shared.DURATION + 1
    assert shared.active(-1, 10) is None and shared.active(-1, 20) is None


def test_bounded_context_is_utf8_safe_and_keeps_new_question():
    item = shared.create(-1, 10)
    item.confirmed = True
    shared.join(item.token, -1, 20)
    for i in range(12):
        shared.add_turn(item, 10 if i % 2 else 20, f'вопрос {i} ' + 'я' * 5000, 'ответ ' + 'я' * 5000)
    assert len(item.turns) == shared.MAX_TURNS
    assert all(len(q.encode()) <= shared.MAX_PIECE_BYTES and len(a.encode()) <= shared.MAX_PIECE_BYTES for _, q, a in item.turns)
    current = 'сейчас ' + 'ы' * 4000
    result = shared.messages(item, 20, current)
    assert result[0].content == SYSTEM_PROMPT
    assert result[-1].content.endswith(current)
    assert sum(len(m.content.encode()) for m in result[1:-1]) <= shared.MAX_CONTEXT_BYTES
    assert all(m.role in {'user', 'assistant'} for m in result[1:-1])


def test_group_trimming_preserves_new_input_and_original_history():
    old = [ChatMessage(role='user' if i % 2 == 0 else 'assistant', content=f'{i} ' + 'я' * 4000) for i in range(14)]
    request = ChatMessage(role='user', content='новый вопрос ' + 'x' * 10000)
    original = [ChatMessage(role='system', content=SYSTEM_PROMPT), *old, request]
    result = trim_group_context(original)
    assert result[0] is original[0] and result[-1] is request
    assert len(result[1:-1]) <= 8
    assert sum(len(m.content.encode()) for m in result[1:-1]) <= 6000
    assert all(len(m.content.encode()) <= 1600 for m in result[1:-1])
    assert len(old[-1].content) > 3000
    assert result[-2].content.startswith('13 ')


async def test_inflight_detection_covers_both_participants():
    item = shared.create(-1, 10)
    item.confirmed = True
    shared.join(item.token, -1, 20)
    assert not shared.has_inflight_for_user(10)
    async with shared.hold(item):
        assert shared.has_inflight_for_user(10) and shared.has_inflight_for_user(20)
        assert not shared.has_inflight_for_user(30)
        assert shared.leave(item.token, -1, 10)
        assert shared.has_inflight_for_user(10) and shared.has_inflight_for_user(20)
    assert not shared.has_inflight_for_user(20)
