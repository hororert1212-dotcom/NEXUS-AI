"""Одноразовое подтверждение удаления известных исходящих сообщений чата."""
import asyncio
import secrets
import time
from datetime import datetime, timedelta

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.exceptions import TelegramRetryAfter
from sqlalchemy import delete, select

from app.database.models import PendingBotMessageDeletion, TrackedBotMessage
from app.database.session import create_session
from app.services.message_cleanup import manager

# Токены привязаны к чату и пользователю; снимок не включает сообщение подтверждения.
_confirmations: dict[str, tuple[int, int, float, list[int]]] = {}


async def prepare(message, actor_id: int):
    chat_id = message.chat.id
    async with manager.lock:
        while not manager.queue.empty():
            await manager._persist_queue()
        async with create_session() as session:
            cutoff = datetime.utcnow() - timedelta(hours=48)
            tracked = (await session.execute(select(TrackedBotMessage.message_id).where(
                TrackedBotMessage.chat_id == chat_id, TrackedBotMessage.sent_at > cutoff))).scalars().all()
            pending = (await session.execute(select(PendingBotMessageDeletion.message_id).where(
                PendingBotMessageDeletion.chat_id == chat_id, PendingBotMessageDeletion.sent_at > cutoff))).scalars().all()
    ids = sorted(set(tracked) | set(pending))
    now = time.monotonic()
    for key, value in list(_confirmations.items()):
        if value[2] < now:
            _confirmations.pop(key, None)
    token = secrets.token_urlsafe(8)
    _confirmations[token] = (chat_id, actor_id, now + 300, ids)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text='🗑 Да, удалить сообщения бота', callback_data=f'clean:run:{token}'),
    ], [InlineKeyboardButton(text='Отмена', callback_data=f'clean:cancel:{token}')]])
    await message.answer(
        f'🗑 Найдено {len(ids)} известных сообщений бота в этом чате за последние 48 часов. '
        'Удалить их без возможности восстановления? Сообщения участников и история в базе не затрагиваются. '
        'Бот не видит полную старую историю: неучтённые сообщения и счета Telegram не удаляются. '
        'Telegram может отказать в удалении. Подтверждение действует 5 минут.', reply_markup=keyboard)


async def confirm(callback, actor_id: int):
    token = callback.data.rsplit(':', 1)[-1]
    item = _confirmations.get(token)
    chat_id = callback.message.chat.id
    if not item or item[0] != chat_id or item[1] != actor_id or item[2] < time.monotonic():
        await callback.answer('Подтверждение недействительно или устарело.', show_alert=True)
        return
    _confirmations.pop(token, None)
    if ':cancel:' in callback.data:
        await callback.answer('Отменено')
        await callback.message.edit_text('Удаление отменено.')
        return
    await callback.answer('Удаляю сообщения бота')
    await callback.message.edit_text(f'⏳ Удаляю известные сообщения бота: {len(item[3])}. Это может занять время.')
    success, failed = 0, 0
    storage_error = False
    for msg_id in item[3]:
        # Очередь автоудаления не должна одновременно удалять тот же ID.
        async with manager.lock:
            deleted = False
            for attempt in range(2):
                try:
                    deleted = await asyncio.wait_for(callback.bot.delete_message(chat_id, msg_id), timeout=8)
                    break
                except TelegramRetryAfter as exc:
                    if attempt == 0 and exc.retry_after <= 60:
                        await asyncio.sleep(max(1, exc.retry_after))
                    else:
                        break
                except Exception:
                    break
            if deleted is True:
                success += 1
                try:
                    async with create_session() as session:
                        await session.execute(delete(TrackedBotMessage).where(TrackedBotMessage.chat_id == chat_id, TrackedBotMessage.message_id == msg_id))
                        await session.execute(delete(PendingBotMessageDeletion).where(PendingBotMessageDeletion.chat_id == chat_id, PendingBotMessageDeletion.message_id == msg_id))
                        await session.commit()
                except Exception:
                    storage_error = True
            else:
                failed += 1
        if storage_error:
            break
        await asyncio.sleep(0.05)
    unattempted = len(item[3]) - success - failed
    note = f' Не обработано: {unattempted}; ошибка сохранения результата.' if storage_error else ''
    await callback.message.edit_text(f'🧹 Удалено: {success}. Не удалось или уже удалены: {failed}.{note} Неучтённые старые сообщения Telegram недоступны боту.')
