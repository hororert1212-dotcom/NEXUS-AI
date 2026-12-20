"""Планирование удаления собственных сообщений бота, без текста переписки."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import Message
from sqlalchemy import delete, select

from app.database.models import PendingBotMessageDeletion
from app.database.session import create_session
from app.services.settings_service import get_raw

logger = logging.getLogger(__name__)
SETTING = 'bot_message_delete_seconds'
MAX_SECONDS = 47 * 3600
METHODS = {'sendMessage', 'sendPhoto', 'sendDocument', 'sendVideo', 'sendAudio',
           'sendVoice', 'sendAnimation', 'sendVideoNote', 'sendSticker', 'sendMediaGroup'}


def parse_interval(value: str) -> int:
    """Целое число и единица; 0/выкл отключает автоудаление."""
    text = (value or '').strip().lower()
    if text in {'0', 'выкл', 'выключить', 'off'}:
        return 0
    match = re.fullmatch(r'(\d+)\s*(с|сек|секунд[аы]?|s|м|мин|минут[аы]?|m|ч|час|час[аов]*|h)', text)
    if not match:
        raise ValueError('Укажите число и единицу: 30 сек, 5 мин или 2 ч; 0 — выключить.')
    number, unit = int(match.group(1)), match.group(2)
    factor = 1 if unit in {'с', 'сек', 'секунда', 'секунды', 'секунд', 's'} else 60 if unit in {'м', 'мин', 'минута', 'минуты', 'минут', 'm'} else 3600
    seconds = number * factor
    if not 1 <= seconds <= MAX_SECONDS:
        raise ValueError('Допустимо от 1 секунды до 47 часов. Для отключения введите 0.')
    return seconds


class MessageCleanup:
    def __init__(self):
        self.interval = 0
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=10000)
        self.lock = asyncio.Lock()
        self.task = None
        self.generation = 0

    async def start(self, bot):
        async with create_session() as session:
            raw = await get_raw(session, SETTING)
        try:
            interval = int(raw or 0)
        except (ValueError, TypeError):
            interval = 0
        self.interval = interval if 1 <= interval <= MAX_SECONDS else 0
        if not self.interval:
            self.generation += 1
            while not self.queue.empty():
                self.queue.get_nowait()
                self.queue.task_done()
            async with create_session() as session:
                await session.execute(delete(PendingBotMessageDeletion))
                await session.commit()
        self.task = asyncio.create_task(self._loop(bot), name='message-cleanup')

    async def stop(self):
        if self.task is not None:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None
        async with self.lock:
            while not self.queue.empty():
                try:
                    await self._persist_queue()
                except Exception:
                    logger.warning('Не удалось сохранить очередь автоудаления при остановке')
                    break

    async def configure(self, seconds: int):
        # Выключение отменяет ожидающие задачи, кроме уже завершённых удалений.
        async with self.lock:
            self.interval = seconds
            if not seconds:
                self.generation += 1
                while not self.queue.empty():
                    self.queue.get_nowait()
                    self.queue.task_done()
                async with create_session() as session:
                    await session.execute(delete(PendingBotMessageDeletion))
                    await session.commit()

    async def middleware(self, make_request, bot, method):
        result = await make_request(bot, method)
        if not self.interval or getattr(method, '__api_method__', '') not in METHODS or getattr(method, 'business_connection_id', None):
            return result
        values = result if isinstance(result, list) else [result]
        for message in values:
            if not isinstance(message, Message) or message.chat.type not in {'private', 'group', 'supergroup'}:
                continue
            sent = message.date.astimezone(timezone.utc).replace(tzinfo=None) if message.date.tzinfo else message.date
            entry = (self.generation, message.chat.id, message.message_id, sent, sent + timedelta(seconds=self.interval))
            try:
                self.queue.put_nowait(entry)
            except asyncio.QueueFull:
                logger.warning('Очередь автоудаления заполнена; сообщение не запланировано')
        return result

    async def _persist_queue(self):
        batch = []
        while not self.queue.empty() and len(batch) < 200:
            batch.append(self.queue.get_nowait())
        if not batch:
            return
        try:
            async with create_session() as session:
                session.add_all([PendingBotMessageDeletion(chat_id=c, message_id=m, sent_at=sent, delete_after=due)
                                 for generation, c, m, sent, due in batch if generation == self.generation and self.interval])
                await session.commit()
        except BaseException:
            for item in batch:
                try:
                    self.queue.put_nowait(item)
                except asyncio.QueueFull:
                    logger.warning('Очередь автоудаления заполнена; сообщение не запланировано')
            raise
        finally:
            for _ in batch:
                self.queue.task_done()

    async def _delete_due(self, bot):
        now = datetime.utcnow()
        async with create_session() as session:
            rows = (await session.execute(select(PendingBotMessageDeletion).where(
                PendingBotMessageDeletion.delete_after <= now).order_by(PendingBotMessageDeletion.delete_after).limit(50))).scalars().all()
            # Не удерживаем транзакцию БД во время сетевого запроса.
            items = [(r.id, r.chat_id, r.message_id, r.sent_at) for r in rows]
            await session.rollback()
        for row_id, chat_id, message_id, sent_at in items:
            retry = False
            if now - sent_at >= timedelta(hours=48):
                logger.warning('Не удалось удалить сообщение бота: срок Telegram истёк')
            else:
                try:
                    await asyncio.wait_for(bot.delete_message(chat_id, message_id), timeout=8)
                except (TelegramBadRequest, TelegramForbiddenError):
                    logger.warning('Telegram не удалил сообщение бота (недоступно или нет прав)')
                except TelegramRetryAfter as exc:
                    retry = True
                    # Не держим обработчик и БД в ожидании Telegram.
                    delay = max(1, min(int(exc.retry_after), 300))
                except Exception:
                    retry, delay = True, 30
            async with create_session() as session:
                row = await session.get(PendingBotMessageDeletion, row_id)
                if row is not None:
                    if retry:
                        row.delete_after = datetime.utcnow() + timedelta(seconds=delay)
                    else:
                        await session.delete(row)
                    await session.commit()

    async def _loop(self, bot):
        while True:
            try:
                async with self.lock:
                    await self._persist_queue()
                    if self.interval:
                        await self._delete_due(bot)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning('Ошибка автоудаления; повторим позже')
            await asyncio.sleep(1)


manager = MessageCleanup()
