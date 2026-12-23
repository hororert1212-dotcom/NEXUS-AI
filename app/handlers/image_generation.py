"""Ручная бета генерации: только владелец и только личный чат."""
from __future__ import annotations

import asyncio
import secrets
import re
import time
from html import escape
from types import SimpleNamespace

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BufferedInputFile
import httpx
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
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
_catalogs: dict[int, tuple[str, float, list]] = {}
_selected: dict[int, tuple[str, polza_image.ImageModel]] = {}
_reconcile_pending: dict[int, tuple[str, float, str]] = {}
CATALOG_PAGE = 7
POLL_INTERVAL = 5
POLL_ATTEMPTS = 60


class ImageInputStates(StatesGroup):
    prompt = State()


def _owner_private(obj, user, settings):
    msg = obj.message if isinstance(obj, CallbackQuery) else obj
    return msg is not None and msg.chat.type == 'private' and is_owner(user, settings)


def result_kb(job_id):
    b = InlineKeyboardBuilder()
    b.button(text='🔄 Проверить результат', callback_data='ig:status:' + job_id)
    b.button(text='📋 Все задания', callback_data='ig:jobs')
    b.button(text='🎨 Раздел изображений', callback_data='m:gen_photo')
    b.adjust(1)
    return b.as_markup()


@router.message(Command('image_reconcile'))
async def image_reconcile(message: Message, session, user, settings):
    if not _owner_private(message, user, settings):
        await message.answer('Команда доступна только владельцу в личном чате.')
        return
    job_id = (message.text or '').partition(' ')[2].strip()
    if not re.fullmatch(r'[0-9a-f]{32}', job_id):
        await message.answer('Использование: /image_reconcile ID_задания')
        return
    job = await session.get(MediaBillingJob, job_id, populate_existing=True)
    if (job is None or job.user_id != user.telegram_id or job.kind != 'image'
            or job.status != 'review' or job.provider_id is not None or job.actual_nc is not None):
        await message.answer('Задание не подходит для возврата: требуется review без ID Polza и известной стоимости.')
        return
    from app.services.display_currency import format_balance
    amount = await format_balance(session, user.telegram_id, job.reserved_nc)
    token = secrets.token_urlsafe(12)
    _reconcile_pending[user.telegram_id] = (token, time.monotonic() + 120, job_id)
    b = InlineKeyboardBuilder()
    b.button(text='Подтверждаю: задания и расходов нет', callback_data='ig:reconcile:' + token)
    await message.answer(
        f'Ручная сверка <code>{job_id}</code>. Будет возвращён резерв {escape(amount)}.\n\n'
        'Подтверждайте только после проверки, что в Polza по этой попытке нет ни задания, ни расходов. '
        'Проверка не выполняется автоматически. Отмена — не нажимайте кнопку; срок 2 минуты.',
        reply_markup=b.as_markup(), parse_mode='HTML')


@router.callback_query(F.data.regexp(r'^ig:reconcile:[A-Za-z0-9_-]{16}$'))
async def image_reconcile_confirm(callback: CallbackQuery, session, user, settings):
    if not _owner_private(callback, user, settings):
        await callback.answer('Нет доступа.', show_alert=True)
        return
    token = callback.data.rsplit(':', 1)[1]
    pending = _reconcile_pending.get(user.telegram_id)
    if not pending or pending[0] != token or pending[1] < time.monotonic():
        await callback.answer('Подтверждение истекло или уже использовано.', show_alert=True)
        return
    _reconcile_pending.pop(user.telegram_id, None)
    job_id = pending[2]
    changed = await media_billing.reconcile_unidentified_image_no_charge(
        session, job_id=job_id, user_id=user.telegram_id)
    await session.commit()
    await callback.answer('Сверка завершена.' if changed else 'Состояние изменилось, возврат не выполнен.', show_alert=True)
    if changed:
        await callback.message.answer(f'✅ Резерв задания <code>{job_id}</code> возвращён после вашей ручной сверки. Повторной генерации не было.', parse_mode='HTML')
    else:
        await callback.message.answer('Возврат не выполнен: состояние задания изменилось или резерв уже возвращён.')


@router.callback_query(F.data == 'ig:new')
async def image_new(callback: CallbackQuery, state: FSMContext, user, settings):
    if not _owner_private(callback, user, settings):
        await callback.answer('Генерация доступна только владельцу в личном чате.', show_alert=True)
        return
    b = InlineKeyboardBuilder()
    b.button(text='⬅️ К изображениям', callback_data='m:gen_photo')
    try:
        await callback.message.edit_text(
            '🎨 <b>Новое изображение</b>\n\nОтправьте описание одним сообщением (до 1000 символов). '
            'Затем выберите модель и подтвердите стоимость; до подтверждения платный запрос не отправляется. '
            'Ожидание описания — 10 минут. /cancel — отмена.', reply_markup=b.as_markup(), parse_mode='HTML')
    except TelegramBadRequest:
        await callback.answer('Не удалось открыть ввод. Попробуйте снова.', show_alert=True)
        return
    await state.set_state(ImageInputStates.prompt)
    await state.update_data(image_chat_id=callback.message.chat.id, image_menu_id=callback.message.message_id,
                            image_expires=time.monotonic() + 600)
    await callback.answer()


@router.message(ImageInputStates.prompt, F.text, ~F.text.startswith('/'))
async def image_prompt(message: Message, state: FSMContext, session, user, settings):
    if not _owner_private(message, user, settings):
        await state.clear()
        return
    data = await state.get_data()
    prompt = (message.text or '').strip()
    if data.get('image_expires', 0) < time.monotonic() or data.get('image_chat_id') != message.chat.id:
        await state.clear()
        await message.answer('Время ввода истекло. Откройте «Генерации → Изображения» заново.')
        return
    if not 1 <= len(prompt) <= 1000:
        await message.answer('Описание должно содержать от 1 до 1000 символов. Попробуйте ещё раз или /cancel.')
        return
    await state.clear()
    class MenuTarget:
        async def answer(self, text, **kwargs):
            try:
                return await message.bot.edit_message_text(chat_id=data['image_chat_id'], message_id=data['image_menu_id'], text=text, **kwargs)
            except TelegramBadRequest:
                return await message.answer(text, **kwargs)
    await _choose_image_model(MenuTarget(), session, user, prompt)


@router.message(Command('image'))
async def image_command(message: Message, session, user, settings, state: FSMContext = None):
    if not _owner_private(message, user, settings):
        await message.answer('Бета-генерация доступна только владельцу в личном чате.')
        return
    prompt = (message.text or '').partition(' ')[2].strip()
    if not 1 <= len(prompt) <= 1000:
        await message.answer('Использование: /image описание изображения (от 1 до 1000 символов).')
        return
    if state is not None and await state.get_state() == ImageInputStates.prompt.state:
        await state.clear()
    await _choose_image_model(message, session, user, prompt)


async def _confirmation_content(session, user_id, model_key, token):
    from app.services.display_currency import format_balance
    model = polza_image.MODELS[model_key]
    other_key = 'seed' if model_key == 'z' else 'z'
    other = polza_image.MODELS[other_key]
    reserve = await format_balance(session, user_id, media_billing.rub_to_nc(model.max_rub))
    other_reserve = await format_balance(session, user_id, media_billing.rub_to_nc(other.max_rub))
    b = InlineKeyboardBuilder()
    b.button(text='▶️ Подтвердить одно изображение', callback_data='ig:start:' + token)
    b.button(text=('✨ Z-Image · рекомендуется' if other_key == 'z' else '🎨 Seedream 4'),
             callback_data=f'ig:model:{token}:{other_key}')
    b.button(text='Отмена', callback_data='ig:cancel:' + token)
    b.adjust(1)
    recommendation = ' · рекомендуется и выбрана по умолчанию' if model_key == 'z' else ''
    text = (f'🎨 <b>{escape(model.label)}</b>{recommendation}\n\n'
            f'Резерв: {escape(reserve)}. Другая модель: {escape(other.label)} — резерв {escape(other_reserve)}.\n\n'
            'Описание будет отправлено в Polza и её поставщику. Перед отправкой проверяются цена и поставщик. '
            'Это резерв, не окончательное списание. Автоматических повторов генерации нет; '
            'при неизвестной стоимости резерв остаётся до сверки.\n\n'
            '<b>Нажмите «▶️ Подтвердить одно изображение» для отправки.</b> Пока вы не подтвердили, платный запрос не отправлен.')
    return text, b.as_markup()


async def _choose_image_model(message, session, user, prompt):
    token = secrets.token_urlsafe(12)
    _pending[user.telegram_id] = (token, time.monotonic() + 120, prompt, 'z')
    _catalogs.pop(user.telegram_id, None)
    _selected.pop(user.telegram_id, None)
    text, markup = await _confirmation_content(session, user.telegram_id, 'z', token)
    await message.answer(text, reply_markup=markup, parse_mode='HTML')


@router.callback_query(F.data.regexp(r'^ig:model:[A-Za-z0-9_-]{16}:(flux|z|seed)$'))
async def image_model(callback: CallbackQuery, session, user, settings):
    if not _owner_private(callback, user, settings):
        await callback.answer('Нет доступа.', show_alert=True)
        return
    _, _, token, model_key = callback.data.split(':')
    pending = _pending.get(user.telegram_id)
    if model_key not in ('z', 'seed'):
        await callback.answer('Эта модель больше не доступна. Откройте раздел изображений заново.', show_alert=True)
        return
    if not pending or pending[0] != token or pending[1] < time.monotonic() or pending[3] not in ('z', 'seed'):
        await callback.answer('Выбор истёк или уже использован. Начните заново.', show_alert=True)
        return
    confirm_token = secrets.token_urlsafe(12)
    _pending[user.telegram_id] = (confirm_token, pending[1], pending[2], model_key)
    text, markup = await _confirmation_content(session, user.telegram_id, model_key, confirm_token)
    await callback.answer()
    try:
        await callback.message.edit_text(text, reply_markup=markup, parse_mode='HTML')
    except TelegramBadRequest as exc:
        if 'message is not modified' not in str(exc).lower():
            await callback.message.answer(text, reply_markup=markup, parse_mode='HTML')


@router.callback_query(F.data.regexp(r'^ig:(catalog|pick|unavailable):'))
async def image_catalog_disabled(callback: CallbackQuery):
    # Старые кнопки каталога не могут запустить другие модели.
    await callback.answer('Теперь доступны только Z-Image и Seedream 4. Откройте изображения заново.', show_alert=True)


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
    _catalogs.pop(user.telegram_id, None)
    _selected.pop(user.telegram_id, None)
    await callback.answer('Отменено. Запрос не отправлен.')
    b = InlineKeyboardBuilder()
    b.button(text='⬅️ К изображениям', callback_data='m:gen_photo')
    await callback.message.edit_text('Генерация отменена; новый запрос не отправлен.', reply_markup=b.as_markup())


@router.callback_query(F.data.regexp(r'^ig:start:[A-Za-z0-9_-]{16}$'))
async def image_start(callback: CallbackQuery, session, user, settings):
    if not _owner_private(callback, user, settings):
        await callback.answer('Нет доступа.', show_alert=True)
        return
    token = callback.data.rsplit(':', 1)[1]
    pending = _pending.get(user.telegram_id)
    if (not pending or pending[0] != token or pending[1] < time.monotonic()
            or pending[3] not in ('z', 'seed')):
        await callback.answer('Подтверждение истекло или уже использовано.', show_alert=True)
        return
    lock = _locks.setdefault(user.telegram_id, asyncio.Lock())
    if lock.locked():
        await callback.answer('Предыдущий запрос ещё отправляется.', show_alert=True)
        return
    async with lock:
        _pending.pop(user.telegram_id, None)
        _selected.pop(user.telegram_id, None)
        job_id = secrets.token_hex(16)
        try:
            await callback.answer('Проверяю цену, баланс и лимит…')
        except Exception:
            # Если Telegram не подтвердил нажатие, платный запрос не запускаем.
            try:
                await callback.message.answer('Не удалось подтвердить кнопку. Генерация не отправлена. Отправьте /image заново.')
            except Exception:
                pass
            return
        try:
            await callback.message.edit_text(
                '⏳ Проверяю ключ, цену, баланс и лимит. Запрос на генерацию пока не отправлен. '
                'Это может занять до 30 секунд; повторно кнопку нажимать не нужно.')
            progress = callback.message
        except Exception:
            # Без видимого статуса не запускаем потенциально платный запрос.
            return

        error_note = None

        async def report(event, detail):
            nonlocal error_note
            if event == 'http_error':
                error_note = f'Polza вернула HTTP {detail}.'
            elif event == 'timeout':
                error_note = 'При отправке в Polza истекло время ожидания.'
            elif event == 'unknown':
                error_note = 'Не удалось определить результат отправки в Polza.'
            messages = {
                'dispatching': '⏳ Резерв создан. Отправляю запрос в Polza; не нажимайте повторно. Статус также доступен через /image_jobs.',
                'http_error': f'⚠️ Polza вернула HTTP {detail}. Результат и резерв требуют сверки; не повторяйте запрос вслепую. /image_jobs',
                'timeout': '⚠️ Таймаут при отправке в Polza. Неизвестно, принят ли запрос; не повторяйте вслепую. /image_jobs',
                'unknown': '⚠️ Не удалось определить результат отправки в Polza. Не повторяйте вслепую. /image_jobs',
            }
            if event in messages:
                await progress.edit_text(messages[event])

        try:
            status, url = await polza_image.start(session, user, settings, pending[2], job_id, on_event=report, model_key=pending[3])
        except polza_image.ImageError as exc:
            try:
                await progress.edit_text('❌ Генерация не запущена. ' + escape(str(exc)), parse_mode='HTML')
            except Exception:
                await callback.message.answer('❌ Генерация не запущена. ' + escape(str(exc)), parse_mode='HTML')
            return
        except Exception:
            await session.rollback()
            text = '⚠️ Результат операции неизвестен. Не повторяйте запрос до сверки с Polza и /image_jobs.'
            try:
                await progress.edit_text(text)
            except Exception:
                await callback.message.answer(text)
            return
        job = await session.get(MediaBillingJob, job_id, populate_existing=True)
        if status == 'processing':
            start_tracking(callback.message.bot, callback.message.chat.id, user.telegram_id, settings, job_id)
        try:
            if status == 'processing':
                await progress.edit_text('⏳ Задание принято. Ожидаю результат Polza; статус доступен в /image_jobs.')
            elif status == 'review':
                # Сохраняем сообщение с причиной HTTP/таймаута, если оно было показано.
                pass
            else:
                await progress.edit_text('✅ Ответ Polza получен. Результат и расчёт ниже.')
        except Exception:
            pass
        await show_result(_EditedResultTarget(callback.message), session, user.telegram_id, job_id, status, url, job, note=error_note)



async def _download_image_for_telegram(url):
    """Без ключа, редиректов и прокси; только известные хранилища Polza, до 20 МиБ."""
    from urllib.parse import urlsplit
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or parsed.hostname not in {'storage.polza.ai', 's3.polza.ai'}
                or parsed.port not in (None, 443) or parsed.username is not None or parsed.password is not None):
            return None
    except (TypeError, ValueError):
        return None
    data = bytearray()
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False) as client:
            async with client.stream('GET', url) as response:
                response.raise_for_status()
                if response.status_code != 200:
                    return None
                length = response.headers.get('content-length')
                if length is not None and (not length.isdecimal() or int(length) > 20 * 1024 * 1024):
                    return None
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 20 * 1024 * 1024:
                        return None
    except (httpx.HTTPError, ValueError):
        return None
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        ext = 'png'
    elif data.startswith(b'\xff\xd8\xff'):
        ext = 'jpg'
    elif data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        ext = 'webp'
    else:
        return None
    return bytes(data), ext


async def show_result(message, session, user_id, job_id, status, url, job=None, *, note=None):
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
        'reconciled_zero': '✅ Владелец подтвердил отсутствие задания и расходов в Polza; резерв возвращён после ручной сверки.',
    }
    text = texts.get(status, '⚠️ Неизвестное состояние. Требуется ручная сверка.')
    if note:
        text += '\n' + escape(note)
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
    if not url and status in ('completed', 'settled'):
        text += '\nПровайдер не вернул поддерживаемую ссылку на изображение.'
    text += f'\n\nID задания: <code>{escape(job_id)}</code>'
    if job is not None and job.provider_id:
        text += f'\nID Polza: <code>{escape(job.provider_id)}</code>'
    with preserve_ai_response():
        if url:
            try:
                await message.answer_photo(photo=url, caption=text, reply_markup=result_kb(job_id), parse_mode='HTML')
                return
            except TelegramBadRequest:
                # Только явный отказ Telegram: при сетевом обрыве доставка могла состояться.
                downloaded = await _download_image_for_telegram(url)
                if downloaded is not None:
                    contents, ext = downloaded
                    upload = BufferedInputFile(contents, filename='image.' + ext)
                    if len(contents) <= 10 * 1024 * 1024:
                        try:
                            await message.answer_photo(photo=upload, caption=text, reply_markup=result_kb(job_id), parse_mode='HTML')
                            return
                        except TelegramBadRequest:
                            pass
                        except Exception:
                            await message.answer(text + '\n\n⚠️ Результат отправки файла неизвестен. Проверьте чат, прежде чем повторять.', reply_markup=result_kb(job_id), parse_mode='HTML')
                            return
                    try:
                        await message.answer_document(document=BufferedInputFile(contents, filename='image.' + ext), caption=text, reply_markup=result_kb(job_id), parse_mode='HTML')
                        return
                    except TelegramBadRequest:
                        pass
                    except Exception:
                        await message.answer(text + '\n\n⚠️ Результат отправки документа неизвестен. Проверьте чат, прежде чем повторять.', reply_markup=result_kb(job_id), parse_mode='HTML')
                        return
                text += f'\n\nНе удалось отправить фото в Telegram. <a href="{escape(url, quote=True)}">Открыть изображение</a>'
            except Exception:
                # Неизвестный результат доставки: автоматическая повторная отправка опасна дубликатом.
                text += f'\n\n⚠️ Результат отправки в Telegram неизвестен. Проверьте чат. <a href="{escape(url, quote=True)}">Открыть изображение</a>'
        await message.answer(text, reply_markup=result_kb(job_id), parse_mode='HTML')


class _EditedResultTarget:
    """Ручная проверка обновляет карточку, вместо новых сообщений со статусом."""
    def __init__(self, message):
        self.message = message

    async def answer(self, text, **kwargs):
        try:
            if getattr(self.message, 'photo', None) or getattr(self.message, 'document', None):
                return await self.message.edit_caption(caption=text, **kwargs)
            return await self.message.edit_text(text, **kwargs)
        except TelegramBadRequest as exc:
            if 'message is not modified' in str(exc).lower():
                return None
            raise

    async def answer_photo(self, **kwargs):
        if getattr(self.message, 'photo', None) or getattr(self.message, 'document', None):
            return await self.answer(kwargs['caption'], reply_markup=kwargs.get('reply_markup'), parse_mode=kwargs.get('parse_mode'))
        result = await self.message.answer_photo(**kwargs)
        try:
            await self.message.edit_text('✅ Результат отправлен выше или ниже отдельным изображением.', reply_markup=None)
        except Exception:
            pass
        return result

    async def answer_document(self, **kwargs):
        if getattr(self.message, 'photo', None) or getattr(self.message, 'document', None):
            return await self.answer(kwargs['caption'], reply_markup=kwargs.get('reply_markup'), parse_mode=kwargs.get('parse_mode'))
        result = await self.message.answer_document(**kwargs)
        try:
            await self.message.edit_text('✅ Результат отправлен выше или ниже отдельным документом.', reply_markup=None)
        except Exception:
            pass
        return result


class _ChatTarget:
    """Отправка фонового результата без сохранения объекта запроса Telegram."""
    def __init__(self, bot, chat_id):
        self.bot, self.chat_id = bot, chat_id

    async def answer(self, text, **kwargs):
        return await self.bot.send_message(self.chat_id, text, **kwargs)

    async def answer_photo(self, **kwargs):
        return await self.bot.send_photo(self.chat_id, **kwargs)

    async def answer_document(self, **kwargs):
        return await self.bot.send_document(self.chat_id, **kwargs)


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
        await show_result(_EditedResultTarget(callback.message), session, user.telegram_id, job_id, status, url, job)
        if state is not None and status != 'processing':
            state.delivered.set()



@router.message(Command('image_jobs'))
async def image_jobs(message: Message, session, user, settings):
    if not _owner_private(message, user, settings):
        await message.answer('Команда доступна только владельцу в личном чате.')
        return
    await _show_jobs_menu(message, session, user.telegram_id)


@router.callback_query(F.data == 'ig:jobs')
async def image_jobs_callback(callback: CallbackQuery, session, user, settings, state: FSMContext = None):
    if not _owner_private(callback, user, settings):
        await callback.answer('Нет доступа.', show_alert=True)
        return
    if state is not None and await state.get_state() == ImageInputStates.prompt.state:
        await state.clear()
    await callback.answer()
    await _show_jobs_menu(callback.message, session, user.telegram_id, edit=True)


async def _show_jobs_menu(message, session, user_id, *, edit=False):
    jobs = (await session.execute(select(MediaBillingJob).where(
        MediaBillingJob.user_id == user_id, MediaBillingJob.kind == 'image')
        .order_by(MediaBillingJob.created_at.desc()).limit(10))).scalars().all()
    if not jobs:
        b = InlineKeyboardBuilder()
        b.button(text='⬅️ К изображениям', callback_data='m:gen_photo')
        target = _EditedResultTarget(message) if edit else message
        await target.answer('Заданий изображений пока нет.', reply_markup=b.as_markup())
        return
    b = InlineKeyboardBuilder()
    lines = []
    labels = {'review': 'требует сверки', 'settled': 'рассчитано', 'processing': 'в обработке',
              'dispatching': 'отправка неизвестна', 'reserved': 'резерв', 'cancelled': 'отменено',
              'reconciled_zero': 'резерв возвращён'}
    for index, job in enumerate(jobs, 1):
        label = labels.get(job.status, 'неизвестный статус')
        lines.append(f'{index}. <code>{escape(job.id)}</code> — {label}')
        b.button(text=f'{index}. {label} · {job.id[:8]}', callback_data='ig:status:' + job.id)
    b.button(text='⬅️ К изображениям', callback_data='m:gen_photo')
    b.adjust(1)
    # Нельзя превращать фото одного задания в меню другого: иначе останется чужая картинка.
    target = _EditedResultTarget(message) if edit and not (getattr(message, 'photo', None) or getattr(message, 'document', None)) else message
    await target.answer('🖼 <b>Задания изображений</b>\n\n' + '\n'.join(lines)
                         + '\n\nВыберите задание для проверки. Новая генерация не запускается.',
                         reply_markup=b.as_markup(), parse_mode='HTML')
