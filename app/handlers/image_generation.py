"""Ручная бета генерации: только владелец и только личный чат."""
from __future__ import annotations

import asyncio
import secrets
import time
from html import escape
from types import SimpleNamespace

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
_pending: dict[int, tuple[str, float, str, str | None]] = {}
_locks: dict[int, asyncio.Lock] = {}
_tracking: dict[str, SimpleNamespace] = {}
POLL_INTERVAL = 5
POLL_ATTEMPTS = 60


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
    _pending[user.telegram_id] = (token, time.monotonic() + 120, prompt, None)
    from app.services.display_currency import format_balance
    b = InlineKeyboardBuilder()
    reserves = []
    for key, model in polza_image.MODELS.items():
        amount = await format_balance(session, user.telegram_id, media_billing.rub_to_nc(model.max_rub))
        reserves.append(f'• {escape(model.label)}: резерв {escape(amount)}')
        label = '💰 Z-Image — дешевле' if key == polza_image.DEFAULT_MODEL else model.label
        b.button(text=label, callback_data=f'ig:model:{token}:{key}')
    b.button(text='Отмена', callback_data='ig:cancel:' + token)
    b.adjust(1)
    await message.answer('🎨 <b>Выберите модель для одного изображения</b>\n\n'
        + '\n'.join(reserves) + '\n\n'
        'Это размеры резерва, не гарантия итоговой цены. Каталог проверяется перед отправкой. '
        'Пока ничего не отправлено; после выбора потребуется подтверждение. Выбор действует 2 минуты.',
        reply_markup=b.as_markup(), parse_mode='HTML')


@router.callback_query(F.data.regexp(r'^ig:model:[A-Za-z0-9_-]{16}:(z|seed)$'))
async def image_model(callback: CallbackQuery, session, user, settings):
    if not _owner_private(callback, user, settings):
        await callback.answer('Нет доступа.', show_alert=True)
        return
    _, _, token, model_key = callback.data.split(':')
    pending = _pending.get(user.telegram_id)
    if not pending or pending[0] != token or pending[1] < time.monotonic() or pending[3] is not None:
        await callback.answer('Выбор истёк или уже использован. Отправьте /image заново.', show_alert=True)
        return
    model = polza_image.MODELS.get(model_key)
    if model is None:
        await callback.answer('Модель недоступна.', show_alert=True)
        return
    # Новый токен не позволяет старому подтверждению оплатить другую модель.
    confirm_token = secrets.token_urlsafe(12)
    _pending[user.telegram_id] = (confirm_token, pending[1], pending[2], model_key)
    from app.services.display_currency import format_balance
    reserve = await format_balance(session, user.telegram_id, media_billing.rub_to_nc(model.max_rub))
    b = InlineKeyboardBuilder()
    b.button(text='▶️ Подтвердить одно изображение', callback_data='ig:start:' + confirm_token)
    b.button(text='Отмена', callback_data='ig:cancel:' + confirm_token)
    b.adjust(1)
    await callback.answer()
    await callback.message.answer(
        f'🎨 <b>{escape(model.label)}</b>\n\n'
        'Описание будет отправлено в Polza и её поставщику. '
        f'Резерв: {escape(reserve)}. Перед отправкой проверяется актуальный тариф выбранной модели. '
        'Автоматических повторов генерации нет. При обрыве или неизвестной стоимости резерв останется до ручной сверки. '
        'Стоимость у провайдера может отличаться; подтверждение действует до истечения исходных 2 минут.',
        reply_markup=b.as_markup(), parse_mode='HTML')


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
    if (not pending or pending[0] != token or pending[1] < time.monotonic()
            or pending[3] not in polza_image.MODELS):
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
            status, url = await polza_image.start(session, user, settings, pending[2], job_id, model_key=pending[3])
        except polza_image.ImageError as exc:
            await callback.message.answer(str(exc), reply_markup=result_kb(job_id))
            return
        except Exception:
            await session.rollback()
            await callback.message.answer('⚠️ Результат отправки неизвестен. Не повторяйте запрос до сверки с Polza. /image_jobs')
            return
        job = await session.get(MediaBillingJob, job_id, populate_existing=True)
        if status == 'processing':
            start_tracking(callback.message.bot, callback.message.chat.id, user.telegram_id, settings, job_id)
        await show_result(callback.message, session, user.telegram_id, job_id, status, url, job)


async def show_result(message, session, user_id, job_id, status, url, job=None):
    """Показывает только учтённую сумму; резерв не выдаётся за стоимость."""
    texts = {
        'processing': '⏳ Задание принято. Бот проверит готовность автоматически; повторной генерации не будет.',
        'completed': '✅ Изображение готово.',
        'settled': '✅ Результат задания.',
        'failed': '❌ Генерация не завершилась.',
        'review': '⚠️ Результат или стоимость требуют ручной сверки с Polza. Не повторяйте запрос вслепую.',
        'dispatching': '⚠️ Ответ на отправку потерян. Сверьте расходы и задания в Polza; повторно не отправляйте.',
        'reserved': '⚠️ Задание осталось в резерве до отправки. Требуется ручная проверка.',
        'cancelled': 'Задание отменено до отправки.',
    }
    text = texts.get(status, '⚠️ Неизвестное состояние. Требуется ручная сверка.')
    if job is not None:
        from app.services.display_currency import format_balance, format_charge
        if job.status == 'settled' and job.actual_nc is not None:
            charge = await format_charge(session, user_id, job.actual_nc)
            text += f'\n💳 Списано: {escape(charge)}'
        elif job.status in ('reserved', 'dispatching', 'processing', 'review'):
            try:
                held = await format_balance(session, user_id, job.reserved_nc)
            except Exception:
                held = f'{job.reserved_nc:g} NC'
            text += f'\n🔒 Удержан резерв: {escape(held)} (не итоговая стоимость).'
            if job.status == 'review' and job.actual_nc is not None:
                try:
                    reported = await format_balance(session, user_id, job.actual_nc)
                except Exception:
                    reported = f'{job.actual_nc:g} NC'
                text += f'\nРасчёт по данным провайдера: {escape(reported)}; итоговое списание требует сверки.'
            elif job.status == 'review':
                text += '\nИтоговая стоимость пока неизвестна.'
        elif job.status == 'cancelled':
            text += '\nРезерв возвращён.'
    if not url and status == 'completed':
        text += '\nПровайдер не вернул поддерживаемую ссылку на изображение.'
    text += f'\n\nID задания: <code>{escape(job_id)}</code>'
    if job is not None and job.provider_id:
        text += f'\nID Polza: <code>{escape(job.provider_id)}</code>'
    with preserve_ai_response():
        if url:
            try:
                await message.answer_photo(photo=url, caption=text, reply_markup=result_kb(job_id), parse_mode='HTML')
                return
            except Exception:
                # Telegram может не загрузить URL или отклонить формат. Не повторяем генерацию.
                text += f'\n\nНе удалось отправить фото в Telegram. <a href="{escape(url, quote=True)}">Открыть изображение</a>'
        await message.answer(text, reply_markup=result_kb(job_id), parse_mode='HTML')


class _ChatTarget:
    """Отправка фонового результата без сохранения объекта запроса Telegram."""
    def __init__(self, bot, chat_id):
        self.bot, self.chat_id = bot, chat_id

    async def answer(self, text, **kwargs):
        return await self.bot.send_message(self.chat_id, text, **kwargs)

    async def answer_photo(self, **kwargs):
        return await self.bot.send_photo(self.chat_id, **kwargs)


def start_tracking(bot, chat_id, user_id, settings, job_id):
    if job_id in _tracking:
        return
    state = SimpleNamespace(lock=asyncio.Lock(), delivered=asyncio.Event(), task=None)
    _tracking[job_id] = state
    state.task = asyncio.create_task(_track_result(bot, chat_id, user_id, settings, job_id, state))


async def _track_result(bot, chat_id, user_id, settings, job_id, state):
    """Только GET: таймер живёт в процессе, после перезапуска доступна ручная проверка."""
    from app.database.session import create_session
    target = _ChatTarget(bot, chat_id)
    try:
        for _ in range(POLL_ATTEMPTS):
            try:
                await asyncio.wait_for(state.delivered.wait(), timeout=POLL_INTERVAL)
                return
            except asyncio.TimeoutError:
                pass
            async with state.lock:
                if state.delivered.is_set():
                    return
                try:
                    async with create_session() as session:
                        status, url = await polza_image.check(session, user_id, settings, job_id)
                        if status == 'processing':
                            continue
                        job = await session.get(MediaBillingJob, job_id, populate_existing=True)
                        await show_result(target, session, user_id, job_id, status, url, job)
                        state.delivered.set()
                        return
                except Exception:
                    # При сбое сети повторяем только опрос; данные и ключи не логируем.
                    continue
        try:
            await target.answer('⏳ Результат ещё не получен. Проверьте его кнопкой в /image_jobs; новая генерация не запускается.')
        except Exception:
            pass  # Пользователь может восстановить результат через /image_jobs.
    finally:
        if _tracking.get(job_id) is state:
            _tracking.pop(job_id, None)


@router.callback_query(F.data.regexp(r'^ig:status:[0-9a-f]{32}$'))
async def image_status(callback: CallbackQuery, session, user, settings):
    if not _owner_private(callback, user, settings):
        await callback.answer('Нет доступа.', show_alert=True)
        return
    job_id = callback.data.rsplit(':', 1)[1]
    await callback.answer('Проверяю…')
    state = _tracking.get(job_id)
    lock = state.lock if state else asyncio.Lock()
    async with lock:
        try:
            status, url = await polza_image.check(session, user.telegram_id, settings, job_id)
        except polza_image.ImageError as exc:
            await callback.message.answer(escape(str(exc)), parse_mode='HTML')
            return
        job = await session.get(MediaBillingJob, job_id, populate_existing=True)
        await show_result(callback.message, session, user.telegram_id, job_id, status, url, job)
        if state is not None and status != 'processing':
            state.delivered.set()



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
        await show_result(message, session, user.telegram_id, job.id, job.status, None, job)
