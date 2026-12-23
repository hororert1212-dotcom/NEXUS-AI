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


async def test_stream_progress_turns_into_final_answer(monkeypatch):
    monkeypatch.setattr(request_progress, "INTERVAL", 0.01)
    status = SimpleNamespace(edit_text=AsyncMock())
    target = SimpleNamespace(answer=AsyncMock(return_value=status))
    async def operation(reserve, delta, estimate):
        reserve("Qwen", Decimal("10"))
        delta("Привет, ")
        await asyncio.sleep(0.025)
        delta("мир!")
        return ChatOutcome(ok=True, text="Привет, мир!", credits_spent=Decimal("1"))
    outcome = await request_progress.run_with_progress(target, operation, streaming=True)
    updates = [call.args[0] for call in status.edit_text.await_args_list]
    assert any("формирует ответ" in update and "Привет" in update for update in updates)
    assert updates[-1] == "Привет, мир!"
    assert outcome.first_part_delivered


async def test_stream_edit_failure_falls_back_to_normal_delivery():
    status = SimpleNamespace(edit_text=AsyncMock(side_effect=RuntimeError("Telegram error")))
    target = SimpleNamespace(answer=AsyncMock(return_value=status))
    async def operation(reserve, delta, estimate):
        delta("ответ")
        return ChatOutcome(ok=True, text="ответ")
    outcome = await request_progress.run_with_progress(target, operation, streaming=True)
    assert not outcome.first_part_delivered


async def test_streamed_answer_is_not_sent_twice():
    from app.handlers.chat import _send_ai_answer
    from app.utils.request_progress import STREAM_PART_LIMIT
    message = SimpleNamespace(answer=AsyncMock())
    text = "a" * (STREAM_PART_LIMIT + 20)
    outcome = ChatOutcome(ok=True, text=text, first_part_delivered=True)
    await _send_ai_answer(message, outcome, SimpleNamespace())
    calls = message.answer.await_args_list
    assert calls[0].args[0] == "a" * 20
    assert calls[1].args[0].startswith("🤖")
    assert len(calls) == 2


async def test_telegram_rate_limit_pauses_updates_without_losing_answer(monkeypatch):
    from aiogram.exceptions import TelegramRetryAfter
    from aiogram.methods import EditMessageText

    monkeypatch.setattr(request_progress, "INTERVAL", 0.01)
    limited = TelegramRetryAfter(method=EditMessageText(text="test"), message="Too Many Requests", retry_after=1)
    status = SimpleNamespace(edit_text=AsyncMock(side_effect=limited))
    target = SimpleNamespace(answer=AsyncMock(return_value=status))

    async def operation(reserve, delta, estimate):
        delta("Часть ответа")
        await asyncio.sleep(0.05)
        return ChatOutcome(ok=True, text="Полный ответ", credits_spent=Decimal("1"))

    result = await request_progress.run_with_progress(target, operation, streaming=True)
    assert result.ok and result.text == "Полный ответ"
    assert not result.first_part_delivered  # обработчик отправит ответ обычным сообщением
    assert status.edit_text.await_count == 1


async def test_stream_displays_live_estimate_separately_from_reserve(monkeypatch):
    monkeypatch.setattr(request_progress, "INTERVAL", 0.01)
    status = SimpleNamespace(edit_text=AsyncMock())
    target = SimpleNamespace(answer=AsyncMock(return_value=status))

    async def operation(reserve, delta, estimate):
        reserve("Qwen", Decimal("20"))
        estimate(100, 0, Decimal("1"))
        await asyncio.sleep(0.025)
        delta("ответ")
        estimate(100, 20, Decimal("1.2"))
        await asyncio.sleep(0.025)
        return ChatOutcome(ok=True, text="ответ", credits_spent=Decimal("1.15"))

    outcome = await request_progress.run_with_progress(target, operation, streaming=True)
    updates = [call.args[0] for call in status.edit_text.await_args_list]
    assert any("Резерв: 20" in value and "Сейчас примерно: 1 NC" in value for value in updates)
    assert any("Сейчас примерно: 1.2 NC" in value for value in updates)
    assert outcome.credits_spent == Decimal("1.15")


async def test_stream_progress_is_preserved_in_private_cleanup_queue(db):
    from datetime import datetime, timezone
    from aiogram.types import Chat, Message
    from app.services import message_cleanup
    service = message_cleanup.MessageCleanup()
    service.interval = 900
    outgoing = Message(message_id=42, date=datetime.now(timezone.utc), chat=Chat(id=400, type='private'), text='working')
    status = SimpleNamespace(edit_text=AsyncMock())
    async def send(*args, **kwargs):
        await service.middleware(AsyncMock(return_value=outgoing), None, SimpleNamespace(__api_method__='sendMessage'))
        return status
    target = SimpleNamespace(answer=send)
    async def operation(reserve, delta, estimate):
        delta('ответ')
        return ChatOutcome(ok=True, text='ответ')
    outcome = await request_progress.run_with_progress(target, operation, streaming=True)
    assert outcome.first_part_delivered
    entry = service.queue.get_nowait()
    assert entry[3] == 42 and entry[5] is None


async def test_final_progress_uses_charge_formatter_and_preserves_result():
    status = SimpleNamespace(edit_text=AsyncMock())
    target = SimpleNamespace(answer=AsyncMock(return_value=status))
    async def operation(notify):
        return ChatOutcome(ok=True, text='ответ', credits_spent=Decimal('3000'))
    formatter = AsyncMock(return_value='≈ −1.49 ₽ (−3000 NC)')
    outcome = await request_progress.run_with_progress(target, operation, format_charge=formatter)
    formatter.assert_awaited_once_with(Decimal('3000'))
    assert 'Списано: ≈ −1.49 ₽ (−3000 NC)' in status.edit_text.await_args.args[0]
    assert outcome.credits_spent == Decimal('3000')


@pytest.mark.parametrize('lang, expected', [('en', 'Charged:'), ('kk', 'Есептен шығарылды:'), ('unknown', 'Списано:')])
async def test_progress_is_translated_without_changing_result(lang, expected):
    status = SimpleNamespace(edit_text=AsyncMock())
    target = SimpleNamespace(answer=AsyncMock(return_value=status))
    async def operation(notify):
        return ChatOutcome(ok=True, text='model answer', credits_spent=Decimal('3'))
    outcome = await request_progress.run_with_progress(target, operation, lang=lang)
    assert outcome.text == 'model answer' and outcome.credits_spent == Decimal('3')
    assert expected in status.edit_text.await_args.args[0]
