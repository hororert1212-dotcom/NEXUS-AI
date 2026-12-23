"""Ручная бета генерации: только владелец и только личный чат."""
from __future__ import annotations

import asyncio
import secrets
import time
from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select

from app.core.permissions import is_owner
from app.database.models import MediaBillingJob
from app.services import media_billing, polza_image
from app.services.message_cleanup import preserve_ai_response

router = Router(name='image_generation')
_pending: dict[int, tuple[str, float, str]] = {}
_locks: dict[int, asyncio.Lock] = {}


def _owner_private(obj, user, settings):
    msg = obj.message if isinstance(obj, CallbackQuery) else obj
    return msg is not None and msg.chat.type == 'private' and is_owner(user, settings)


def result_kb(job_id):
    b = InlineKeyboardBuilder()
    b.button(text='🔄 Проверить результат', callback_data='ig:status:' + job_id)
    b.button(text='🎨 Раздел изображений', callback_data='m:gen_photo')
    b.adjust(1)
    return b.as_markup()


@router.message(Command('image'))
async def image_command(message: Message, session, user, settings):
    if not _owner_private(message, user, settings):
        await message.answer('Бета-генерация доступна только владельцу в личном чате.')
        return
    prompt = (message.text or '').partition(' ')[2].strip()
    if not 1 <= len(prompt) <= 1000:
        await message.answer('Использование: /image описание изображения (от 1 до 1000 символов).')
        return
    token = secrets.token_urlsafe(12)
    _pending[user.telegram_id] = (token, time.monotonic() + 120, prompt)
    from app.services.display_currency import format_balance
    reserve = await format_balance(session, user.telegram_id, media_billing.rub_to_nc(polza_image.MAX_COST_RUB))
    b = InlineKeyboardBuilder()
    b.button(text='▶️ Подтвердить одно изображение', callback_data='ig:start:' + token)
    b.button(text='Отмена', callback_data='ig:cancel:' + token)
    b.adjust(1)
    await message.answer('🎨 <b>Бета: одно изображение</b>\n\n'
        'Описание будет отправлено в Polza и её поставщику. Модель Seedream 4, размер 1K, без автоматических повторов. '
        f'Резерв: {escape(reserve)}. Каталог проверяется перед отправкой. '
        'Стоимость у провайдера может отличаться; при обрыве или неизвестной стоимости резерв остаётся до ручной проверки. '
        'Кнопка действует 2 минуты.', reply_markup=b.as_markup(), parse_mode='HTML')


@router.callback_query(F.data.regexp(r'^ig:cancel:[A-Za-z0-9_-]{16}$'))
async def image_cancel(callback: CallbackQuery, user, settings):
    if not _owner_private(callback, user, settings):
        await callback.answer('Нет доступа.', show_alert=True)
        return
    token = callback.data.rsplit(':', 1)[1]
    pending = _pending.get(user.telegram_id)
    if not pending or pending[0] != token:
        await callback.answer('Подтверждение уже использовано или истекло.', show_alert=True)
        return
    _pending.pop(user.telegram_id, None)
    await callback.answer('Отменено. Запрос не отправлен.')
    await callback.message.answer('Генерация отменена; новый запрос не отправлен.')


@router.callback_query(F.data.regexp(r'^ig:start:[A-Za-z0-9_-]{16}$'))
async def image_start(callback: CallbackQuery, session, user, settings):
    if not _owner_private(callback, user, settings):
        await callback.answer('Нет доступа.', show_alert=True)
        return
    token = callback.data.rsplit(':', 1)[1]
    pending = _pending.get(user.telegram_id)
    if not pending or pending[0] != token or pending[1] < time.monotonic():
        await callback.answer('Подтверждение истекло или уже использовано.', show_alert=True)
        return
    lock = _locks.setdefault(user.telegram_id, asyncio.Lock())
    if lock.locked():
        await callback.answer('Предыдущий запрос ещё отправляется.', show_alert=True)
        return
    _pending.pop(user.telegram_id, None)
    job_id = secrets.token_hex(16)
    await callback.answer('Отправляю одно задание…')
    async with lock:
        try:
            status, url = await polza_image.start(session, user, settings, pending[2], job_id)
        except polza_image.ImageError as exc:
            await callback.message.answer(str(exc), reply_markup=result_kb(job_id))
            return
        except Exception:
            await session.rollback()
            await callback.message.answer('⚠️ Результат отправки неизвестен. Не повторяйте запрос до сверки с Polza. /image_jobs')
            return
        job = await session.get(MediaBillingJob, job_id, populate_existing=True)
        await show_result(callback.message, job_id, status, url, job.provider_id if job else None)


async def show_result(message, job_id, status, url, provider_id=None):
    texts = {
        'processing': '⏳ Задание принято. Нажмите «Проверить результат» позже; повторной генерации не будет.',
        'completed': '✅ Изображение готово.',
        'settled': '✅ Задание уже рассчитано.',
        'failed': '❌ Генерация не завершилась. Стоимость учтена по ответу провайдера.',
        'review': '⚠️ Результат или стоимость требуют ручной сверки с Polza. Резерв остаётся удержанным; не повторяйте вслепую.',
        'dispatching': '⚠️ Ответ на отправку потерян. Сверьте расходы и задания в Polza; повторно не отправляйте.',
        'reserved': '⚠️ Задание осталось в резерве до отправки. Требуется ручная проверка.',
        'cancelled': 'Задание отменено до отправки.',
    }
    text = texts.get(status, '⚠️ Неизвестное состояние. Требуется ручная сверка.')
    if url:
        text += f'\n\n<a href="{escape(url, quote=True)}">Открыть изображение</a>'
    elif status == 'completed':
        text += '\nПровайдер не вернул поддерживаемую ссылку на изображение.'
    text += f'\n\nID задания: <code>{escape(job_id)}</code>'
    if provider_id:
        text += f'\nID Polza: <code>{escape(provider_id)}</code>'
    with preserve_ai_response():
        await message.answer(text, reply_markup=result_kb(job_id), parse_mode='HTML')


@router.callback_query(F.data.regexp(r'^ig:status:[0-9a-f]{32}$'))
async def image_status(callback: CallbackQuery, session, user, settings):
    if not _owner_private(callback, user, settings):
        await callback.answer('Нет доступа.', show_alert=True)
        return
    job_id = callback.data.rsplit(':', 1)[1]
    await callback.answer('Проверяю…')
    try:
        status, url = await polza_image.check(session, user.telegram_id, settings, job_id)
    except polza_image.ImageError as exc:
        await callback.message.answer(escape(str(exc)), parse_mode='HTML')
        return
    job = await session.get(MediaBillingJob, job_id, populate_existing=True)
    await show_result(callback.message, job_id, status, url, job.provider_id if job else None)


@router.message(Command('image_jobs'))
async def image_jobs(message: Message, session, user, settings):
    if not _owner_private(message, user, settings):
        await message.answer('Команда доступна только владельцу в личном чате.')
        return
    jobs = (await session.execute(select(MediaBillingJob).where(
        MediaBillingJob.user_id == user.telegram_id, MediaBillingJob.kind == 'image')
        .order_by(MediaBillingJob.created_at.desc()).limit(10))).scalars().all()
    if not jobs:
        await message.answer('Заданий изображений пока нет.')
        return
    for job in jobs:
        await show_result(message, job.id, job.status, None, job.provider_id)
