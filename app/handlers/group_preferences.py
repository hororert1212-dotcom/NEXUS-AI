"""Личные настройки участника для всех его групп."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select

from app.ai import registry
from app.database.models import AIModel, GroupPreferences, Provider
from app.handlers.groups import _group_lock
from app.services import group_memory
from app.services.limits import effective_plan

router = Router(name="group_preferences")
router.callback_query.filter(F.message.chat.type == "private")


async def _edit_message(callback: CallbackQuery, text: str, markup=None) -> None:
    """Навигация изменяет текущий экран; старые недоступные сообщения заменяем."""
    editor = getattr(callback.message, 'edit_text', None)
    if callable(editor):
        try:
            await editor(text, reply_markup=markup, parse_mode=None)
            return
        except TelegramBadRequest as exc:
            if 'not modified' in str(exc).lower():
                return
    await callback.message.answer(text, reply_markup=markup, parse_mode=None)


async def _show(callback: CallbackQuery, session, user) -> None:
    prefs = await session.get(GroupPreferences, user.telegram_id)
    model = await session.get(AIModel, prefs.model_id) if prefs and prefs.model_id else None
    style = group_memory.STYLES.get(prefs.style if prefs else "normal", group_memory.STYLES["normal"])[0]
    length = group_memory.LENGTHS.get(prefs.length if prefs else "standard", group_memory.LENGTHS["standard"])[0]
    memory = group_memory.memory_on(prefs)
    model_label = model.display_name if model else "модель группы"
    rows = [
        [InlineKeyboardButton(text=f"🤖 Модель: {model_label}", callback_data="gp:models:0")],
        [InlineKeyboardButton(text=f"🎨 Стиль: {style}", callback_data="gp:style")],
        [InlineKeyboardButton(text=f"📏 Длина: {length}", callback_data="gp:length")],
        [InlineKeyboardButton(text=f"🧠 Память: {'вкл' if memory else 'выкл'}", callback_data="gp:memory")],
        [InlineKeyboardButton(text="🗑 Очистить мою память групп", callback_data="gp:clear")],
        [InlineKeyboardButton(text="⬅️ Назад к настройкам", callback_data="m:settings")],
    ]
    text = (
        "👥 Настройки для групп\n\n"
        f"🤖 Модель: {model_label}\n🎨 Стиль: {style}\n📏 Длина: {length}\n"
        f"🧠 Память: {'включена' if memory else 'выключена'}\n\n"
        "Действуют только для ваших запросов в группах, отдельно от личных чатов. "
        "Память хранится отдельно для каждой группы и участника; её содержимое передаётся выбранной модели и может появиться в ответе. "
        "При выключении старые записи сохраняются, но не используются; их можно удалить кнопкой ниже.\n\n"
        "Если за группу платит владелец, для защиты его баланса личная модель участника не применяется; действует модель группы."
    )
    await _edit_message(callback, text, InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data == "gp:home")
async def group_preferences_home(callback: CallbackQuery, session, user) -> None:
    await callback.answer()
    await _show(callback, session, user)


@router.callback_query(F.data.in_({"gp:style", "gp:length", "gp:memory"}))
async def group_preferences_toggle(callback: CallbackQuery, session, user) -> None:
    lock = _group_lock(0, user.telegram_id)
    if lock.locked():
        await callback.answer("Дождитесь завершения ваших групповых запросов.", show_alert=True)
        return
    async with lock:
        prefs = await group_memory.get_or_create_preferences(session, user.telegram_id)
        if callback.data == "gp:style":
            values = list(group_memory.STYLES)
            prefs.style = values[(values.index(prefs.style) + 1) % len(values)] if prefs.style in values else values[0]
        elif callback.data == "gp:length":
            values = list(group_memory.LENGTHS)
            prefs.length = values[(values.index(prefs.length) + 1) % len(values)] if prefs.length in values else values[0]
        else:
            prefs.memory_enabled = not prefs.memory_enabled
        await session.commit()
        if callback.data == 'gp:memory' and not prefs.memory_enabled:
            from app.services import group_shared
            group_shared.end_for_user(user.telegram_id)
    await callback.answer("Сохранено")
    await _show(callback, session, user)


@router.callback_query(F.data.startswith("gp:models:"))
async def group_preferences_models(callback: CallbackQuery, session, user, settings) -> None:
    try:
        page = max(0, int(callback.data.rsplit(":", 1)[-1]))
    except ValueError:
        await callback.answer("Некорректная страница", show_alert=True)
        return
    rows = (await session.execute(select(AIModel, Provider).join(Provider, AIModel.provider_id == Provider.id)
                                  .order_by(AIModel.priority, AIModel.id))).all()
    plan = effective_plan(user, settings).value
    available = []
    for model, provider in rows:
        if not await registry.model_selectable(session, model, provider, settings):
            continue
        try:
            registry.ensure_access(model, plan)
        except registry.ModelAccessError:
            continue
        available.append(model)
    pages = max(1, (len(available) + 7) // 8)
    page = min(page, pages - 1)
    keyboard = [[InlineKeyboardButton(text=model.display_name, callback_data=f"gp:model:{model.id}")]
                for model in available[page * 8:(page + 1) * 8]]
    nav = []
    if page:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"gp:models:{page-1}"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"gp:models:{page+1}"))
    if nav:
        keyboard.append(nav)
    keyboard.append([InlineKeyboardButton(text="Использовать модель группы", callback_data="gp:model:0")])
    keyboard.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="gp:home")])
    await callback.answer()
    await _edit_message(callback, f"🤖 Моя модель в группах · {page + 1}/{pages}\nПри оплате владельцем действует модель группы.",
                        InlineKeyboardMarkup(inline_keyboard=keyboard))


@router.callback_query(F.data.startswith("gp:model:"))
async def group_preferences_model(callback: CallbackQuery, session, user, settings) -> None:
    try:
        model_id = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer("Некорректная модель", show_alert=True)
        return
    if model_id:
        model = await session.get(AIModel, model_id)
        provider = await session.get(Provider, model.provider_id) if model else None
        if model is None or provider is None or not await registry.model_selectable(session, model, provider, settings):
            await callback.answer("Модель недоступна", show_alert=True)
            return
        try:
            registry.ensure_access(model, effective_plan(user, settings).value)
        except registry.ModelAccessError:
            await callback.answer("Модель недоступна на вашем тарифе", show_alert=True)
            return
    lock = _group_lock(0, user.telegram_id)
    if lock.locked():
        await callback.answer("Дождитесь завершения ваших групповых запросов.", show_alert=True)
        return
    async with lock:
        prefs = await group_memory.get_or_create_preferences(session, user.telegram_id)
        prefs.model_id = model_id or None
        await session.commit()
    await callback.answer("Модель сохранена")
    await _show(callback, session, user)


@router.callback_query(F.data == "gp:clear")
async def group_preferences_clear_confirm(callback: CallbackQuery) -> None:
    rows = [[InlineKeyboardButton(text="🗑 Да, очистить память групп", callback_data="gp:clear_yes")],
            [InlineKeyboardButton(text="Отмена", callback_data="gp:home")]]
    await callback.answer()
    await _edit_message(callback,
        "Удалить вашу сохранённую историю бота и диалогов двух ИИ во всех группах? "
        "Личные диалоги, балансы и настройки не изменятся. Общие диалоги с вашим участием завершатся. Сообщения в Telegram не удаляются; журнал списаний и метаданные запросов сохраняются.",
        InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data == "gp:clear_yes")
async def group_preferences_clear(callback: CallbackQuery, session, user) -> None:
    lock = _group_lock(0, user.telegram_id)
    if lock.locked():
        await callback.answer("Сначала дождитесь завершения групповых запросов.", show_alert=True)
        return
    async with lock:
        from app.services import group_shared
        if group_shared.has_inflight_for_user(user.telegram_id):
            await callback.answer("Дождитесь завершения общего запроса обоих участников.", show_alert=True)
            return
        group_shared.end_for_user(user.telegram_id)
        await group_memory.clear_user_group_memory(session, user.telegram_id)
        await session.commit()
    await callback.answer("Групповая память очищена")
    await _show(callback, session, user)
