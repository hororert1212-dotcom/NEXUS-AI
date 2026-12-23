"""Выборочная диагностика: реальные текстовые запросы и честный статус медиа."""
from __future__ import annotations

import asyncio
import secrets
import time
from html import escape

from aiogram import F, Router
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.admin.common import admin_edit, ensure_admin
from app.ai import router as model_router
from app.ai.providers.base import ChatMessage
from app.core.permissions import Permission
from app.keyboards.admin import quick_checks_kb
from app.services import chat_service
from app.services.limits import effective_plan

router = Router(name='quick_checks')
# Одноразовое подтверждение привязано к пользователю; не переживает перезапуск.
_confirmations: dict[int, tuple[str, float, int]] = {}
_locks: dict[int, asyncio.Lock] = {}
PAGE_SIZE = 8


async def available_models(session, user, settings):
    entries = await model_router.list_for_user(session, effective_plan(user, settings).value, settings)
    return [m for m, _provider, usable, _allowed in entries if usable]


@router.callback_query(F.data == 'qc:menu')
async def menu(callback: CallbackQuery, user, settings):
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    await admin_edit(callback, '🔎 <b>Быстрая проверка</b>\n\nВыберите одну модель или раздел. '
                     'Для ИИ можно запустить короткий платный запрос после отдельного подтверждения. '
                     'Медиа пока показывают только состояние подключения.', quick_checks_kb())


@router.callback_query(F.data.regexp(r'^qc:models:\d{1,6}$'))
async def models(callback: CallbackQuery, session, user, settings):
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    entries = await available_models(session, user, settings)
    pages = max(1, (len(entries) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(int(callback.data.rsplit(':', 1)[1]), pages - 1)
    b = InlineKeyboardBuilder()
    for model in entries[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
        b.button(text=model.display_name[:45], callback_data=f'qc:model:{model.id}')
    if page:
        b.button(text='⬅️', callback_data=f'qc:models:{page - 1}')
    if page + 1 < pages:
        b.button(text='➡️', callback_data=f'qc:models:{page + 1}')
    b.button(text='⬅️ К проверкам', callback_data='qc:menu')
    b.adjust(1)
    text = f'🤖 <b>Выберите текстовую модель</b> · {page + 1}/{pages}\nТолько доступные вашему тарифу модели.'
    if not entries:
        text += '\nДоступных моделей нет.'
    await admin_edit(callback, text, b.as_markup())


@router.callback_query(F.data.regexp(r'^qc:model:\d{1,18}$'))
async def model_confirm(callback: CallbackQuery, session, user, settings):
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    mid = int(callback.data.rsplit(':', 1)[1])
    model = next((m for m in await available_models(session, user, settings) if m.id == mid), None)
    if model is None:
        await callback.answer('Модель недоступна.', show_alert=True)
        return
    token = secrets.token_urlsafe(12)
    _confirmations[user.telegram_id] = (token, time.monotonic() + 120, mid)
    b = InlineKeyboardBuilder()
    b.button(text='▶️ Подтвердить один запрос', callback_data=f'qc:run:{token}')
    b.button(text='⬅️ Отмена', callback_data='qc:models:0')
    b.adjust(1)
    await admin_edit(callback, f'🧪 <b>{escape(model.display_name[:100])}</b>\n\n'
        'Будет отправлено только слово «Привет», без истории, с лимитом ответа 8 токенов. '
        'Запрос может быть платным: применяются обычные лимиты и списания NC с вашего баланса. '
        'При таймауте провайдер может начислить расход. Подтверждение действует 2 минуты.', b.as_markup())


@router.callback_query(F.data.regexp(r'^qc:run:[A-Za-z0-9_-]{16}$'))
async def model_run(callback: CallbackQuery, session, user, settings):
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    token = callback.data.rsplit(':', 1)[1]
    pending = _confirmations.get(user.telegram_id)
    if pending is None or pending[0] != token or pending[1] < time.monotonic():
        await callback.answer('Подтверждение устарело или уже использовано.', show_alert=True)
        return
    lock = _locks.setdefault(user.telegram_id, asyncio.Lock())
    if lock.locked():
        await callback.answer('Проверка уже выполняется.', show_alert=True)
        return
    _confirmations.pop(user.telegram_id, None)
    async with lock:
        model = next((m for m in await available_models(session, user, settings) if m.id == pending[2]), None)
        if model is None:
            await callback.answer('Модель больше недоступна.', show_alert=True)
            return
        name, slug = model.display_name, model.slug
        await callback.answer('Проверяю одну модель…')
        try:
            outcome = await chat_service.handle_text(session, user, settings, 'Привет', kind='model_check',
                preferred_slug=slug, require_preferred=True, max_tokens=8, total_timeout=30,
                stateless_messages=[ChatMessage(role='user', content='Привет')])
            from app.services.display_currency import format_charge
            charge = await format_charge(session, user.telegram_id, outcome.credits_spent)
            labels = {'timeout': 'таймаут', 'auth': 'ошибка доступа', 'rate_limit': 'ограничение частоты',
                      'quota': 'квота провайдера', 'unavailable': 'недоступна', 'bad_request': 'запрос отклонён',
                      'empty_response': 'пустой ответ', 'pricing_unconfigured': 'цена не подтверждена',
                      'no_model': 'модель недоступна', 'insufficient_credits': 'недостаточно NC',
                      'budget_exceeded': 'лимит бюджета', 'request_quota': 'лимит запросов'}
            result = '✅ Получен ответ' if outcome.ok else '⚠️ ' + labels.get(outcome.error_kind, 'ошибка проверки')
            text = (f'🧪 <b>{escape(name[:100])}</b>\n{result}\nУчтено ботом: {charge}.\n\n'
                    'Проверен только короткий текстовый запрос, не качество и не мультимодальность. '
                    'При таймауте или сбое расходы провайдера могут отличаться.')
        except Exception:
            await session.rollback()
            text = ('⚠️ Внутренняя ошибка проверки. Не повторяйте запрос до сверки '
                    'баланса и расходов провайдера: результат может быть неизвестен.')
        await callback.message.answer(text, reply_markup=quick_checks_kb(), parse_mode='HTML')


SECTION_TEXT = {
    'image': ('Изображения', 'Доступна экспериментальная команда владельца /image в личном чате. Живая проверка здесь ещё не проводилась.'),
    'video': ('Видео', 'Генерация ещё не подключена; проверить реальным запросом нельзя.'),
    'music': ('Музыка', 'Генерация ещё не подключена; проверить реальным запросом нельзя.'),
    'sounds': ('Звуки', 'Генерация не подключена. В документации Polza упомянут suno/sounds; интеграция и стоимость ещё не проверены.'),
    'model3d': ('3D', 'Генерация не подключена. В документации Polza описаны входные параметры 3D; модели и стоимость ещё не проверены.'),
    'voice': ('Голос', 'Передача голоса моделям Polza и Ollama и озвучка не подключены. Можно отдельно проверить метаданные моделей в разделе «Голос»; это не реальный аудиозапрос.'),
}


@router.callback_query(F.data.regexp(r'^qc:section:(image|video|music|sounds|model3d|voice)$'))
async def section(callback: CallbackQuery, user, settings):
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    key = callback.data.rsplit(':', 1)[1]
    title, message = SECTION_TEXT[key]
    if key == 'voice':
        from app.services.local_speech import configured
        message += (' Локальное распознавание настроено, но реальная работа здесь не проверялась.'
                    if configured(settings) else ' Локальное распознавание не настроено.')
    b = InlineKeyboardBuilder()
    if key == 'voice':
        b.button(text='🎙 Открыть раздел голоса', callback_data='m:voice')
    b.button(text='⬅️ К проверкам', callback_data='qc:menu')
    b.adjust(1)
    await admin_edit(callback, f'🔎 <b>{title}</b>\n\n{message}\n\nЭто статус кода и настроек, а не проверка генерации. Запросы не отправлены, NC не списаны.', b.as_markup())
