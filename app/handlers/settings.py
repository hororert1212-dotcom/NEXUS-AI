"""Настройки пользователя: уведомления, рассылка, удаление данных."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Message

from app.database.models import User
from app.keyboards.user import settings_kb
from app.states import PersonalCleanupStates

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

router = Router(name="user_settings")


async def _edit(callback: CallbackQuery, text: str, markup=None) -> None:
    try:
        await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
        await callback.answer()
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc):
            await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
        await callback.answer()


async def show_settings(
    callback: CallbackQuery, session: "AsyncSession", user: User
) -> None:
    from app.services.interface_language import language
    lang = await language(session, user.telegram_id)
    if lang == 'en':
        text = "⚙️ <b>Settings</b>\n\nThe main menu, chat, profile, subscriptions and settings are available in English. Some screens and messages remain in Russian."
    elif lang == 'kk':
        text = "⚙️ <b>Баптаулар</b>\n\nБасты мәзір, чат, профиль, жазылымдар мен баптаулар қазақ тілінде қолжетімді. Кейбір экрандар мен хабарламалар әзірге орыс тілінде."
    else:
        text = (
            "⚙️ <b>Настройки</b>\n\n"
            f"📢 Рассылка: {'выкл' if user.mute_broadcast else 'вкл'}\n"
            f"🔔 Уведомления о лимитах: {'вкл' if user.notify_limits else 'выкл'}\n\n"
            "Управляйте уведомлениями и рассылкой или удалите историю диалогов."
        )
    await _edit(callback, text, settings_kb(user.mute_broadcast, user.notify_limits, lang))


@router.callback_query(F.data == 'u:languages')
async def languages_menu(callback: CallbackQuery, session, user: User) -> None:
    if callback.message.chat.type != 'private' or callback.message.chat.id != user.telegram_id:
        await callback.answer('Доступно в личном чате.', show_alert=True)
        return
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from app.services.interface_language import LANGUAGES, language
    selected = await language(session, user.telegram_id)
    b = InlineKeyboardBuilder()
    for code, label in LANGUAGES.items():
        b.button(text=('✅ ' if code == selected else '') + label, callback_data='u:language:' + code)
    b.button(text='⬅️ Settings / Баптаулар / Настройки', callback_data='m:settings')
    b.adjust(1)
    await _edit(callback, '🌐 Language / Тіл / Язык\n\nMain menu, chat, profile, subscriptions and settings are translated. Some screens remain in Russian.\nБасты мәзір, чат, профиль, жазылымдар мен баптаулар аударылған. Кейбір экрандар орыс тілінде.', b.as_markup())


@router.callback_query(F.data.startswith('u:language:'))
async def language_pick(callback: CallbackQuery, session, user: User) -> None:
    if callback.message.chat.type != 'private' or callback.message.chat.id != user.telegram_id:
        await callback.answer('Доступно в личном чате.', show_alert=True)
        return
    from app.services.interface_language import LANGUAGES
    from app.services.settings_service import set_value
    code = callback.data.rsplit(':', 1)[-1]
    if code not in LANGUAGES:
        await callback.answer('Язык недоступен', show_alert=True)
        return
    await set_value(session, f'interface_language:{user.telegram_id}', code, user.telegram_id)
    await session.commit()
    await show_settings(callback, session, user)


@router.callback_query(F.data == "u:currencies")
async def currencies_menu(callback: CallbackQuery, session, user: User) -> None:
    if callback.message.chat.type != 'private' or callback.message.chat.id != user.telegram_id:
        await callback.answer('Доступно в личном чате.', show_alert=True)
        return
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from app.services.settings_service import get_raw
    from app.services.interface_language import language
    selected = await get_raw(session, f'display_currency:{user.telegram_id}') or 'RUB'
    lang = await language(session, user.telegram_id)
    labels = {
        'ru': (['Рубли ₽', 'Доллары $', 'Тенге ₸', 'Telegram Stars ⭐', 'NC'], '⬅️ Настройки', '💱 <b>Валюта отображения</b>\n\nЭквивалент приблизительный; учёт остаётся в NC. Это не денежный остаток и не возможность вывода.'),
        'en': (['Rubles ₽', 'US dollars $', 'Tenge ₸', 'Telegram Stars ⭐', 'NC'], '⬅️ Settings', '💱 <b>Display currency</b>\n\nThe equivalent is approximate; accounting remains in NC. It is not a cash balance and cannot be withdrawn.'),
        'kk': (['Рубль ₽', 'АҚШ доллары $', 'Теңге ₸', 'Telegram Stars ⭐', 'NC'], '⬅️ Баптаулар', '💱 <b>Көрсету валютасы</b>\n\nБаламалы сома шамамен көрсетіледі; есеп NC түрінде жүргізіледі. Бұл ақша балансы емес және оны шешіп алу мүмкін емес.'),
    }
    titles, back, description = labels[lang]
    b = InlineKeyboardBuilder()
    for code, label in zip(('RUB', 'USD', 'KZT', 'STAR', 'NC'), titles):
        b.button(text=('✅ ' if selected == code else '') + label, callback_data='u:currency:' + code)
    b.button(text=back, callback_data='m:settings')
    b.adjust(1)
    await _edit(callback, description, b.as_markup())


@router.callback_query(F.data.startswith("u:currency:"))
async def currency_pick(callback: CallbackQuery, session, user: User) -> None:
    if callback.message.chat.type != 'private' or callback.message.chat.id != user.telegram_id:
        await callback.answer('Доступно в личном чате.', show_alert=True)
        return
    from app.services.display_currency import LABELS
    from app.services.settings_service import set_value
    code = callback.data.rsplit(':', 1)[-1]
    if code not in LABELS:
        await callback.answer('Неизвестная валюта', show_alert=True)
        return
    await set_value(session, f'display_currency:{user.telegram_id}', code, user.telegram_id)
    await session.commit()
    await currencies_menu(callback, session, user)


@router.callback_query(F.data == "u:mute")
async def cb_mute(
    callback: CallbackQuery, session: "AsyncSession", user: User
) -> None:
    user.mute_broadcast = not user.mute_broadcast
    await session.flush()
    await show_settings(callback, session, user)


@router.callback_query(F.data == "u:notify")
async def cb_notify(
    callback: CallbackQuery, session: "AsyncSession", user: User
) -> None:
    user.notify_limits = not user.notify_limits
    await session.flush()
    await show_settings(callback, session, user)


@router.callback_query(F.data == "u:deldata")
async def cb_deldata(callback: CallbackQuery) -> None:
    from app.keyboards.user import delete_data_kb

    await _edit(
        callback,
        "🗑 <b>Удаление данных</b>\n\n"
        "Будет удалена вся история диалогов с ИИ.\n"
        "Действие необратимо. Продолжить?",
        delete_data_kb(1),
    )


@router.callback_query(F.data.startswith("u:default_models:"))
async def default_models(callback: CallbackQuery, session, user: User, settings) -> None:
    if callback.message.chat.type != 'private' or callback.message.chat.id != user.telegram_id:
        await callback.answer('Доступно в личном чате.', show_alert=True)
        return
    from app.ai.router import list_for_user
    from app.services.limits import effective_plan
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from app.services.settings_service import get_raw
    try:
        page = max(0, int(callback.data.rsplit(':', 1)[-1]))
    except ValueError:
        await callback.answer('Некорректная страница', show_alert=True)
        return
    entries = [(m, p) for m, p, usable, allowed in await list_for_user(session, effective_plan(user, settings).value, settings) if usable and allowed]
    pages = max(1, (len(entries) + 7) // 8)
    page = min(page, pages - 1)
    selected = await get_raw(session, f'personal_default_model:{user.telegram_id}')
    b = InlineKeyboardBuilder()
    for model, provider in entries[page*8:(page+1)*8]:
        marker = '✅ ' if selected == 'slug:' + model.slug else ''
        b.button(text=f'{marker}{model.display_name}', callback_data=f'u:default_pick:{model.id}')
    if page:
        b.button(text='⬅️ Предыдущая', callback_data=f'u:default_models:{page-1}')
    if page + 1 < pages:
        b.button(text='Следующая ➡️', callback_data=f'u:default_models:{page+1}')
    b.button(text='🤖 AUTO', callback_data='u:default_pick:0')
    b.button(text='⬅️ Настройки', callback_data='m:settings')
    b.adjust(1)
    await _edit(callback, f'🤖 Модель по умолчанию для новых личных диалогов · {page+1}/{pages}\nСуществующие диалоги и группы не изменятся.', b.as_markup())


@router.callback_query(F.data.startswith('u:default_pick:'))
async def default_pick(callback: CallbackQuery, session, user: User, settings) -> None:
    if callback.message.chat.type != 'private' or callback.message.chat.id != user.telegram_id:
        await callback.answer('Доступно в личном чате.', show_alert=True)
        return
    from app.ai import registry
    from app.database.models import AIModel, Provider
    from app.services.limits import effective_plan
    from app.services.settings_service import set_value
    try:
        model_id = int(callback.data.rsplit(':', 1)[-1])
    except ValueError:
        await callback.answer('Модель не найдена', show_alert=True)
        return
    value, label = 'auto', 'AUTO'
    if model_id:
        model = await session.get(AIModel, model_id)
        provider = await session.get(Provider, model.provider_id) if model else None
        if not model or not provider or not registry.model_usable(model, provider, settings):
            await callback.answer('Модель недоступна', show_alert=True)
            return
        try:
            registry.ensure_access(model, effective_plan(user, settings).value)
            from app.ai.pricing import is_polza, model_credit_rate
            if is_polza(provider):
                await model_credit_rate(session, model)
        except (registry.ModelAccessError, ValueError):
            await callback.answer('Модель или её тариф недоступны', show_alert=True)
            return
        value, label = 'slug:' + model.slug, model.display_name
    await set_value(session, f'personal_default_model:{user.telegram_id}', value, user.telegram_id)
    await session.commit()
    from html import escape
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    keyboard = InlineKeyboardBuilder()
    keyboard.button(text='⬅️ Настройки', callback_data='m:settings')
    await _edit(callback, f'✅ По умолчанию для новых личных диалогов: {escape(label)}. Создайте /new; текущий диалог и группы не изменены.', keyboard.as_markup())


@router.callback_query(F.data == 'u:autodelete')
async def personal_autodelete(callback: CallbackQuery, user: User, state) -> None:
    if callback.message.chat.type != 'private' or callback.message.chat.id != user.telegram_id:
        await callback.answer('Доступно в личном чате.', show_alert=True)
        return
    from app.states import PersonalCleanupStates
    from app.services.message_cleanup import manager
    interval = manager.chat_intervals.get(user.telegram_id, manager.interval)
    await state.set_state(PersonalCleanupStates.interval)
    await callback.answer()
    await callback.message.answer(f'🧹 Автоудаление сообщений бота в этом ЛС: {interval} сек. Введите, например, 30 сек, 5 мин, 2 ч; 0 — выключить. /cancel — отмена. Меняется только этот чат; старые сроки при изменении сохраняются, при 0 — отменяются. Таймер может удалить активное меню, но ответы ИИ в ЛС сохраняются.')


@router.message(PersonalCleanupStates.interval, F.text & ~F.text.startswith('/'))
async def personal_autodelete_value(message: Message, session, user: User, state) -> None:
    if message.chat.type != 'private' or message.chat.id != user.telegram_id:
        return
    from app.services.message_cleanup import CHAT_SETTING, manager, parse_interval, visible_notice
    from app.services.settings_service import set_value
    try:
        seconds = parse_interval(message.text)
    except ValueError as exc:
        await message.answer(f'❌ {exc}')
        return
    await set_value(session, CHAT_SETTING + str(message.chat.id), seconds, user.telegram_id)
    await session.commit()
    try:
        await manager.configure_chat(message.chat.id, seconds)
    except Exception:
        await state.clear()
        await message.answer('⚠️ Настройка сохранена, но применить её сейчас не удалось. Перезапустите бота.')
        return
    await state.clear()
    with visible_notice():
        await message.answer(f'✅ Автоудаление в этом ЛС: {seconds} сек. Таймер удалит подтверждение не раньше чем через 30 секунд.' if seconds else '✅ Автоудаление в этом ЛС выключено; ожидающие удаления этого чата отменены.')


@router.callback_query(F.data == 'u:clear_bot')
async def personal_clear_bot(callback: CallbackQuery, user: User, session) -> None:
    if callback.message.chat.type != 'private' or callback.message.chat.id != user.telegram_id:
        await callback.answer('Доступно в личном чате.', show_alert=True)
        return
    from app.services.message_controls import prepare
    await session.commit()
    await callback.answer()
    await prepare(callback.message, user.telegram_id)


@router.callback_query(F.data.startswith('clean:'))
async def personal_clear_confirm(callback: CallbackQuery, user: User, session) -> None:
    if callback.message.chat.type != 'private' or callback.message.chat.id != user.telegram_id:
        await callback.answer('Доступно в личном чате.', show_alert=True)
        return
    from app.services.message_controls import confirm
    await session.commit()
    await confirm(callback, user.telegram_id)
