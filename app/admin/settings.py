"""⚙️ Настройки системы (администрирование).

Мёртвые кнопки a:settings / a:set_* были без обработчиков — модуль
включает экран настроек и рабочие переключатели (значения хранятся
в БД и имеют приоритет над окружением).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.config import Settings
from app.core.permissions import Permission, has_permission
from app.database.models import User
from app.admin.common import admin_edit, ensure_admin, log_action
from app.keyboards.admin import back_to_dashboard, settings_admin_kb
from app.services import settings_service
from app.states import AdminStates

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

router = Router(name="admin_settings")


async def _screen(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    payments = await settings_service.payments_enabled(session)
    promo = await settings_service.trial_promo_enabled(session)
    daily = await settings_service.get_decimal(
        session, "budget_daily_usd", settings.budget_daily_usd
    )
    monthly = await settings_service.get_decimal(
        session, "budget_monthly_usd", settings.budget_monthly_usd
    )
    rate = await settings_service.get_decimal(
        session, "stars_usd_rate", settings.stars_usd_rate
    )
    from app.services.payments import NC_PER_STAR
    from app.services.message_cleanup import SETTING
    cleanup_seconds = await settings_service.get_raw(session, SETTING)
    cleanup_label = "900 сек" if cleanup_seconds is None else (f"{cleanup_seconds} сек" if cleanup_seconds.isdigit() and int(cleanup_seconds) > 0 else "выкл")
    text = (
        "⚙️ <b>Настройки системы</b>\n\n"
        f"💳 Платежи Stars: {'вкл' if payments else 'выкл'}\n"
        f"🎁 Пробный TRIAL (акция): {'вкл' if promo else 'выкл'}\n"
        f"🧹 Автоудаление по умолчанию (без личной настройки): {cleanup_label}\n"
        f"💵 Бюджет: {daily} $/день · {monthly} $/мес\n"
        f"💱 Курс Stars→USD: {rate}\n"
        f"🪙 Пополнение: 1 ⭐ = {NC_PER_STAR} NC (фиксированный курс)\n"
        f"📊 При USD_PER_CREDIT={settings.usd_per_credit} номинал 3000 NC = ${settings.usd_per_credit * NC_PER_STAR}; это не доход от Stars.\n\n"
        "Настройки бюджета и аналитики сохраняются в БД и имеют приоритет над .env."
    )
    await admin_edit(callback, text, settings_admin_kb(payments, promo))


@router.callback_query(F.data == "a:settings")
async def cb_settings(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if (
        await ensure_admin(callback, user, settings, Permission.MANAGE_SETTINGS)
        is None
    ):
        return
    await _screen(callback, session, user, settings)


@router.callback_query(F.data.in_({"a:set_payments", "a:payments_off", "a:payments_on"}))
async def cb_set_payments(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if (
        await ensure_admin(callback, user, settings, Permission.MANAGE_SETTINGS)
        is None
    ):
        return
    current = await settings_service.payments_enabled(session)
    action = getattr(callback, "data", None)
    desired = False if action == "a:payments_off" else True if action == "a:payments_on" else not current
    await settings_service.set_value(
        session, "payments_enabled", desired, updated_by=user.telegram_id
    )
    await log_action(
        session, user, settings, "setting_change", "settings",
        "payments_enabled", f"value={desired}",
    )
    await session.commit()
    await _screen(callback, session, user, settings)


@router.callback_query(F.data == "a:set_promo")
async def cb_set_promo(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if (
        await ensure_admin(callback, user, settings, Permission.MANAGE_SETTINGS)
        is None
    ):
        return
    current = await settings_service.trial_promo_enabled(session)
    await settings_service.set_value(
        session, "trial_promo_enabled", not current, updated_by=user.telegram_id
    )
    await log_action(
        session, user, settings, "setting_change", "settings",
        "trial_promo_enabled", f"value={not current}",
    )
    await session.commit()
    await _screen(callback, session, user, settings)


@router.callback_query(F.data == "a:set_autodelete")
async def cb_set_autodelete(callback: CallbackQuery, user: User, settings: Settings, state: FSMContext) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    if callback.message.chat.type != "private":
        await callback.answer("Настройка доступна только в личном чате.", show_alert=True)
        return
    await state.set_state(AdminStates.auto_delete_interval)
    await callback.answer()
    await callback.message.answer(
        "🧹 Общий срок автоудаления для чатов без индивидуальной настройки.\n\n"
        "Введите время, например: 30 сек, 5 мин или 2 ч (от 1 секунды до 47 часов). "
        "0 — выключить и отменить ожидающие удаления в чатах без индивидуальной настройки; /cancel — отмена.\n\n"
        "Сообщения пользователей и история в базе не удаляются. Таймер не продлевается при редактировании; "
        "В ЛС ответы ИИ сохраняются; в группах удаляются и ответы бота. "
        "Счета Telegram Stars и сообщения, отправленные другими способами, не затрагиваются. "
        "Telegram может отказать в удалении, в том числе после 48 часов."
    )


@router.message(AdminStates.auto_delete_interval, F.text & ~F.text.startswith("/"))
async def on_autodelete_interval(message: Message, session: "AsyncSession", user: User,
                                 settings: Settings, state: FSMContext) -> None:
    if not has_permission(user, settings, Permission.MANAGE_KEYS) or message.chat.type != "private":
        await state.clear()
        await message.answer("⛔ Настройка доступна владельцу в личном чате.")
        return
    from app.services.message_cleanup import SETTING, manager, parse_interval
    try:
        seconds = parse_interval(message.text or "")
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    await settings_service.set_value(session, SETTING, seconds, user.telegram_id)
    await log_action(session, user, settings, "setting_change", "settings", SETTING, f"seconds={seconds}")
    await session.commit()
    try:
        await manager.configure(seconds)
    except Exception:
        await state.clear()
        await message.answer("⚠️ Настройка сохранена, но применить её сейчас не удалось. Перезапустите бота и проверьте журнал.")
        return
    await state.clear()
    if seconds:
        await message.answer(f"✅ Автоудаление новых сообщений бота включено: через {seconds} сек. Старые сообщения не затронуты; ранее запланированные сохраняют свой срок.")
    else:
        await message.answer("✅ Общий срок выключен; ожидающие удаления в чатах без индивидуальной настройки отменены. Другие чаты не изменены.")


# ------------------------------------------------------------- бюджеты


@router.callback_query(F.data == "a:set_budgets")
async def cb_set_budgets(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    if (
        await ensure_admin(callback, user, settings, Permission.MANAGE_SETTINGS)
        is None
    ):
        return
    await state.set_state(AdminStates.budget_value)
    await state.update_data(stage="daily")
    await callback.answer()
    await callback.message.answer(
        "💵 Дневной бюджет в USD (например <code>5</code>,0 — операции блокируются):"
    )


@router.message(AdminStates.budget_value, F.text)
async def on_budget_value(
    message: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    if not has_permission(user, settings, Permission.MANAGE_SETTINGS):
        await state.clear()
        await message.answer("⛔ Нет прав для этого действия")
        return
    try:
        value = Decimal((message.text or "").strip().replace(",", "."))
    except InvalidOperation:
        await message.answer("❌ Введите число, например 5 или 100.5")
        return
    if not value.is_finite() or value < 0:
        await message.answer("❌ Значение не может быть отрицательным.")
        return

    data = await state.get_data()
    if data.get("stage") == "daily":
        await state.update_data(daily=str(value), stage="monthly")
        await message.answer(
            "💵 Месячный бюджет в USD (например <code>100</code>):"
        )
        return

    daily = data.get("daily", "0")
    await settings_service.set_value(
        session, "budget_daily_usd", daily, updated_by=user.telegram_id
    )
    await settings_service.set_value(
        session, "budget_monthly_usd", str(value), updated_by=user.telegram_id
    )
    await log_action(
        session, user, settings, "setting_change", "settings",
        "budgets", f"daily={daily} monthly={value}",
    )
    await session.commit()
    await state.clear()
    await message.answer(
        f"✅ Бюджеты сохранены: {daily} $/день · {value} $/мес",
        reply_markup=back_to_dashboard(),
    )


# ------------------------------------------------------------- курс Stars


@router.callback_query(F.data == "a:set_rate")
async def cb_set_rate(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    if (
        await ensure_admin(callback, user, settings, Permission.MANAGE_SETTINGS)
        is None
    ):
        return
    await state.set_state(AdminStates.rate_value)
    await callback.answer()
    await callback.message.answer(
        "💱 Курс Stars → USD (например <code>0.01</code>):"
    )


@router.message(AdminStates.rate_value, F.text)
async def on_rate_value(
    message: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    if not has_permission(user, settings, Permission.MANAGE_SETTINGS):
        await state.clear()
        await message.answer("⛔ Нет прав для этого действия")
        return
    try:
        value = Decimal((message.text or "").strip().replace(",", "."))
    except InvalidOperation:
        await message.answer("❌ Введите число, например 0.01")
        return
    if not value.is_finite() or not Decimal("0") <= value <= Decimal("10"):
        await message.answer("❌ Разумный диапазон: от 0 до 10.")
        return
    await settings_service.set_value(
        session, "stars_usd_rate", str(value), updated_by=user.telegram_id
    )
    await log_action(
        session, user, settings, "setting_change", "settings",
        "stars_usd_rate", f"value={value}",
    )
    await session.commit()
    await state.clear()
    await message.answer(
        f"✅ Курс сохранён: 1 ⭐ = {value} $",
        reply_markup=back_to_dashboard(),
    )


@router.callback_query(F.data == "a:set_nc_rate")
async def cb_nc_rate(callback: CallbackQuery, user: User, settings: Settings, state: FSMContext) -> None:
    # Старые сообщения с этой кнопкой не должны менять фиксированный курс.
    if await ensure_admin(callback, user, settings, Permission.MANAGE_SETTINGS) is None:
        return
    await state.clear()
    await callback.answer("Курс фиксирован: 1 ⭐ = 3000 NC.", show_alert=True)


@router.message(AdminStates.nc_rate, F.text)
async def on_nc_rate(message: Message, session: "AsyncSession", user: User, settings: Settings, state: FSMContext) -> None:
    # Завершаем старое состояние, открытое до обновления.
    await state.clear()
    await message.answer("Курс фиксирован: 1 ⭐ = 3000 NC; настройки не изменены.")
