"""Индикатор времени и резерва NC без вмешательства в выполнение запроса."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from decimal import Decimal
from typing import Awaitable, Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from aiogram.types import Message
    from app.services.chat_service import ChatOutcome

logger = logging.getLogger(__name__)
INTERVAL = 3.0  # не редактируем сообщение каждую секунду из-за ограничений Telegram
API_TIMEOUT = 4.0


async def run_with_progress(
    target: "Message",
    operation: Callable[..., Awaitable["ChatOutcome"]],
    *, streaming: bool = False,
) -> "ChatOutcome":
    """Время обновляется периодически; резерв не является фактическим расходом."""
    started = time.monotonic()
    status = None
    model_name = None
    reserved = None
    preview = ""

    def on_reserved(model: str, amount: Decimal) -> None:
        nonlocal model_name, reserved
        model_name, reserved = model, amount

    def on_delta(chunk: str) -> None:
        nonlocal preview
        preview = (preview + chunk)[-1500:]

    def elapsed() -> int:
        return int(time.monotonic() - started)

    def current_text() -> str:
        stage = "✍️ Модель формирует ответ" if preview else ("🧠 Ожидание ответа модели" if model_name else "⚙️ Подготовка запроса")
        lines = [stage, f"Время: {elapsed()} сек."]
        if model_name is not None:
            lines.append(f"Модель: {model_name}")
        if reserved is not None:
            lines.append(f"Резерв: {reserved:g} NC (не итоговая стоимость)")
        else:
            lines.append("Расчёт резерва…")
        lines.append("Итоговый расход станет известен после ответа.")
        if preview:
            lines.append("\nЧерновик ответа (показывается постепенно):\n" + preview)
        return "\n".join(lines)

    async def safe_edit(text: str) -> None:
        if status is None:
            return
        try:
            await asyncio.wait_for(status.edit_text(text, parse_mode=None), API_TIMEOUT)
        except Exception:  # индикатор не должен прерывать AI-запрос
            logger.debug("Не удалось обновить индикатор запроса", exc_info=True)

    async def update_loop() -> None:
        while True:
            await asyncio.sleep(INTERVAL)
            await safe_edit(current_text())

    try:
        status = await asyncio.wait_for(target.answer(current_text(), parse_mode=None), API_TIMEOUT)
    except Exception:
        logger.debug("Не удалось отправить индикатор запроса", exc_info=True)

    updater = asyncio.create_task(update_loop()) if status is not None else None
    try:
        outcome = await operation(on_reserved, on_delta) if streaming else await operation(on_reserved)
    except BaseException:
        if updater is not None:
            updater.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await updater
        await safe_edit(f"⚠️ Запрос прерван. Время: {elapsed()} сек. Проверьте баланс и историю операций.")
        raise
    if updater is not None:
        updater.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await updater
    if outcome.ok:
        suffix = "\nℹ️ Расход рассчитан приблизительно." if outcome.warnings else ""
        await safe_edit(f"✅ Запрос завершён\nВремя: {elapsed()} сек.\nСписано: {outcome.credits_spent:g} NC{suffix}")
    else:
        await safe_edit(f"⚠️ Запрос не выполнен\nВремя: {elapsed()} сек.\nПодробности — в следующем сообщении.")
    return outcome
