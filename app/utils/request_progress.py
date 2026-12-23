"""Индикатор времени и резерва NC без вмешательства в выполнение запроса."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from decimal import Decimal

from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from app.utils.text import split_message
from app.services.message_cleanup import preserve_ai_response
from typing import Awaitable, Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from aiogram.types import Message
    from app.services.chat_service import ChatOutcome

logger = logging.getLogger(__name__)
INTERVAL = 1.0  # Telegram может потребовать более редкие обновления
API_TIMEOUT = 4.0
STREAM_PART_LIMIT = 1500  # оставляем запас для эмодзи и служебного текста


async def run_with_progress(
    target: "Message",
    operation: Callable[..., Awaitable["ChatOutcome"]],
    *, streaming: bool = False, format_charge=None, lang: str = "ru",
) -> "ChatOutcome":
    """Время обновляется периодически; резерв не является фактическим расходом."""
    started = time.monotonic()
    status = None
    model_name = None
    reserved = None
    preview = ""
    current_estimate = None
    preview_clipped = False
    next_edit_at = 0.0

    def on_reserved(model: str, amount: Decimal) -> None:
        nonlocal model_name, reserved
        model_name, reserved = model, amount

    def on_estimate(tokens_in: int, tokens_out: int, cost: Decimal) -> None:
        nonlocal current_estimate
        current_estimate = (tokens_in, tokens_out, cost)

    def on_delta(chunk: str) -> None:
        nonlocal preview, preview_clipped
        combined = preview + chunk
        if len(combined) > STREAM_PART_LIMIT:
            preview_clipped = True
        preview = combined[:STREAM_PART_LIMIT]

    def elapsed() -> int:
        return int(time.monotonic() - started)

    phrases = {
        'ru': ('✍️ Модель формирует ответ', '🧠 Ожидание ответа модели', '⚙️ Подготовка запроса', 'Время', 'сек.', 'Модель', 'Резерв', 'не итоговая стоимость', 'Расчёт резерва…', 'Сейчас примерно', 'вход', 'выход', 'токенов', 'Это оценка, итоговый расход станет известен после ответа.', 'Продолжение появится после завершения ответа.', '⚠️ Запрос прерван. Время: {time} сек. Проверьте баланс и историю операций.', 'ℹ️ Расход рассчитан приблизительно.', '✅ Запрос завершён', 'Списано', '⚠️ Запрос не выполнен', 'Подробности — в следующем сообщении.'),
        'en': ('✍️ The model is generating a response', '🧠 Waiting for the model', '⚙️ Preparing the request', 'Time', 'sec.', 'Model', 'Reserved', 'not the final charge', 'Calculating reserve…', 'Current estimate', 'input', 'output', 'tokens', 'This is an estimate; the final charge is known after the response.', 'The rest will appear when the response is complete.', '⚠️ Request interrupted. Time: {time} sec. Check your balance and transaction history.', 'ℹ️ The charge is an estimate.', '✅ Request completed', 'Charged', '⚠️ Request failed', 'Details are in the next message.'),
        'kk': ('✍️ Модель жауап жазып жатыр', '🧠 Модель жауабын күту', '⚙️ Сұрау дайындалуда', 'Уақыт', 'сек.', 'Модель', 'Резерв', 'соңғы шығын емес', 'Резерв есептелуде…', 'Ағымдағы бағалау', 'кіріс', 'шығыс', 'токен', 'Бұл — бағалау; соңғы шығын жауаптан кейін белгілі болады.', 'Жалғасы жауап аяқталғаннан кейін көрсетіледі.', '⚠️ Сұрау үзілді. Уақыт: {time} сек. Баланс пен операциялар тарихын тексеріңіз.', 'ℹ️ Шығын шамамен есептелді.', '✅ Сұрау аяқталды', 'Есептен шығарылды', '⚠️ Сұрау орындалмады', 'Толығырақ келесі хабарламада.'),
    }
    phrases = phrases.get(lang, phrases['ru'])
    generating, waiting, preparing, time_label, seconds, model_label, reserve_label, not_final, computing, estimate_label, incoming, outgoing, token_label, estimate_note, continued, interrupted, approximate, completed, charged, failed, details = phrases

    def current_text() -> str:
        stage = generating if preview else (waiting if model_name else preparing)
        lines = [stage, f"{time_label}: {elapsed()} {seconds}"]
        if model_name is not None:
            lines.append(f"{model_label}: {model_name}")
        if reserved is not None:
            lines.append(f"{reserve_label}: {reserved:g} NC ({not_final})")
        else:
            lines.append(computing)
        if current_estimate is not None:
            tokens_in, tokens_out, cost = current_estimate
            lines.append(f"{estimate_label}: {cost:g} NC ({incoming} ~{tokens_in}, {outgoing} ~{tokens_out} {token_label})")
        lines.append(estimate_note)
        if preview:
            lines.append("\n" + preview)
            if preview_clipped:
                lines.append("\n" + continued)
        return "\n".join(lines)

    async def safe_edit(text: str) -> bool:
        nonlocal next_edit_at
        if status is None or time.monotonic() < next_edit_at:
            return False
        try:
            await asyncio.wait_for(status.edit_text(text, parse_mode=None), API_TIMEOUT)
            return True
        except TelegramRetryAfter as exc:
            next_edit_at = time.monotonic() + exc.retry_after
            logger.debug("Telegram ограничил частоту обновлений на %s с", exc.retry_after)
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return True
            logger.debug("Не удалось обновить сообщение запроса", exc_info=True)
        except Exception:  # индикатор не должен прерывать AI-запрос
            logger.debug("Не удалось обновить сообщение запроса", exc_info=True)
        return False

    async def update_loop() -> None:
        while True:
            await asyncio.sleep(INTERVAL)
            await safe_edit(current_text())

    try:
        # Прогресс может превратиться в первую часть ответа после потокового edit.
        with preserve_ai_response():
            status = await asyncio.wait_for(target.answer(current_text(), parse_mode=None), API_TIMEOUT)
    except Exception:
        logger.debug("Не удалось отправить индикатор запроса", exc_info=True)

    updater = asyncio.create_task(update_loop()) if status is not None else None
    try:
        outcome = await operation(on_reserved, on_delta, on_estimate) if streaming else await operation(on_reserved)
    except BaseException:
        if updater is not None:
            updater.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await updater
        await safe_edit(interrupted.format(time=elapsed()))
        raise
    if updater is not None:
        updater.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await updater
    if outcome.ok:
        if streaming and preview and outcome.text:
            parts = split_message(outcome.text, limit=STREAM_PART_LIMIT)
            if parts:
                outcome.first_part_delivered = await safe_edit(parts[0])
        if not outcome.first_part_delivered:
            suffix = "\n" + approximate if outcome.warnings else ""
            cost = f"{outcome.credits_spent:g} NC"
            if format_charge is not None:
                try:
                    cost = await format_charge(outcome.credits_spent)
                except Exception:
                    logger.warning("Не удалось отобразить эквивалент списания")
            await safe_edit(f"{completed}\n{time_label}: {elapsed()} {seconds}\n{charged}: {cost}{suffix}")
    else:
        await safe_edit(f"{failed}\n{time_label}: {elapsed()} {seconds}\n{details}")
    return outcome
