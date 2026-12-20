"""Индикатор времени и расходов: без настоящих вызовов Telegram и ИИ."""
import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.utils import request_progress
from app.services.chat_service import ChatOutcome


async def test_progress_shows_reserve_then_actual(monkeypatch):
    monkeypatch.setattr(request_progress, "INTERVAL", 0.01)
    status = SimpleNamespace(edit_text=AsyncMock())
    target = SimpleNamespace(answer=AsyncMock(return_value=status))
    async def operation(notify):
        notify("Тестовая модель", Decimal("25.000"))
        await asyncio.sleep(0.035)
        return ChatOutcome(ok=True, text="ответ", credits_spent=Decimal("1.5"))
    result = await request_progress.run_with_progress(target, operation)
    assert result.ok
    updates = [call.args[0] for call in status.edit_text.await_args_list]
    assert any("Резерв: 25" in text and "не итоговая" in text for text in updates)
    assert any("Модель: Тестовая модель" in text for text in updates)
    assert "Списано: 1.5 NC" in updates[-1]
    count = len(updates)
    await asyncio.sleep(0.025)
    assert status.edit_text.await_count == count  # таймер завершён


async def test_progress_failure_does_not_claim_cost():
    status = SimpleNamespace(edit_text=AsyncMock())
    target = SimpleNamespace(answer=AsyncMock(return_value=status))
    async def operation(notify):
        return ChatOutcome(ok=False, error_kind="insufficient_credits")
    outcome = await request_progress.run_with_progress(target, operation)
    assert not outcome.ok
    assert "не выполнен" in status.edit_text.await_args.args[0]
    assert "Списано" not in status.edit_text.await_args.args[0]


async def test_progress_telegram_failure_does_not_break_request():
    target = SimpleNamespace(answer=AsyncMock(side_effect=RuntimeError("Telegram unavailable")))
    async def operation(notify):
        return ChatOutcome(ok=True, credits_spent=Decimal("3"))
    assert (await request_progress.run_with_progress(target, operation)).ok


async def test_progress_exception_raises_and_stops():
    status = SimpleNamespace(edit_text=AsyncMock())
    target = SimpleNamespace(answer=AsyncMock(return_value=status))
    async def operation(notify):
        raise RuntimeError("example")
    with pytest.raises(RuntimeError):
        await request_progress.run_with_progress(target, operation)
    assert "прерван" in status.edit_text.await_args.args[0]


async def test_progress_actual_estimate_label():
    status = SimpleNamespace(edit_text=AsyncMock())
    target = SimpleNamespace(answer=AsyncMock(return_value=status))
    async def operation(notify):
        return ChatOutcome(ok=True, credits_spent=Decimal("0.1"), warnings=["оценка"])
    await request_progress.run_with_progress(target, operation)
    assert "приблизительно" in status.edit_text.await_args.args[0]


async def test_real_chat_reports_reserved_credits(session, user_factory, settings, fake_provider):
    from app.services import chat_service
    user = await user_factory(user_id=7331, credits="1000")
    updates = []
    outcome = await chat_service.handle_text(session, user, settings, "Привет", on_reserved=lambda m, c: updates.append((m, c)))
    assert outcome.ok and len(updates) == 1 and updates[0][1] > 0
    assert updates[0][1] >= outcome.credits_spent


async def test_stream_progress_shows_draft_then_clears_it(monkeypatch):
    monkeypatch.setattr(request_progress, "INTERVAL", 0.01)
    status = SimpleNamespace(edit_text=AsyncMock())
    target = SimpleNamespace(answer=AsyncMock(return_value=status))
    async def operation(reserve, delta):
        reserve("Qwen", Decimal("10"))
        delta("Привет, ")
        await asyncio.sleep(0.025)
        delta("мир!")
        return ChatOutcome(ok=True, text="Привет, мир!", credits_spent=Decimal("1"))
    await request_progress.run_with_progress(target, operation, streaming=True)
    updates = [call.args[0] for call in status.edit_text.await_args_list]
    assert any("Черновик ответа" in update and "Привет" in update for update in updates)
    assert "Черновик" not in updates[-1] and "Списано: 1 NC" in updates[-1]
