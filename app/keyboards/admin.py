"""Клавиатуры административной панели."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.keyboards.common import back, home


def dashboard_kb() -> InlineKeyboardMarkup:
    """Главная панель — компактная, всё сгруппировано по подменю."""
    b = InlineKeyboardBuilder()
    b.button(text="👥 Пользователи", callback_data="a:users:0")
    b.button(text="💰 Финансы и акции", callback_data="a:money")
    b.button(text="📊 Статистика", callback_data="a:stats")
    b.button(text="🔑 API и модели", callback_data="a:tech")
    b.button(text="📢 Рассылки и поддержка", callback_data="a:comm")
    b.button(text="⚙️ Настройки системы", callback_data="a:settings")
    b.button(text="🩺 Проверить системы и обновить реестры", callback_data="a:system_check")
    b.button(text="🔎 Быстрая проверка по отдельности", callback_data="qc:menu")
    b.button(text="⚡ Проверить топ-20 ИИ Polza", callback_data="a:model_check")
    b.button(text="👤 Пользовательский режим", callback_data="a:exit")
    b.adjust(1)
    return b.as_markup()


def group_kb(items: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    """Групповое подменю панели: items = [(label, callback_data)]."""
    b = InlineKeyboardBuilder()
    for label, cb in items:
        b.button(text=label, callback_data=cb)
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(1, 1, 1, 1, 1)
    return b.as_markup()


def back_to_dashboard() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="⬅️ К панели", callback_data="a:dash")
    return b.as_markup()


def monitoring_kb(auto: bool = False) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🔄 Обновить", callback_data="a:mon")
    if auto:
        b.button(text="⏸ Авто-обновление: вкл", callback_data="a:mon_auto_off")
    else:
        b.button(text="⏸ Авто-обновление: выкл", callback_data="a:mon_auto_on")
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(2, 1, 1)
    return b.as_markup()


def user_list_kb(
    users: list[tuple[int, str, str]], page: int, total_pages: int
) -> InlineKeyboardMarkup:
    """users: (telegram_id, label, plan)."""
    b = InlineKeyboardBuilder()
    for uid, label, plan in users:
        b.button(text=f"{label} · {plan.upper()}", callback_data=f"a:u:{uid}")
    nav = []
    if page > 0:
        nav.append(("⬅️", f"a:users:{page - 1}"))
    if page < total_pages - 1:
        nav.append(("➡️", f"a:users:{page + 1}"))
    for text, data in nav:
        b.button(text=text, callback_data=data)
    b.button(text="🔍 Поиск", callback_data="a:usearch")
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(1, 1, 2, 1, 1)
    return b.as_markup()


def user_card_kb(user_id: int, blocked: bool) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="💎 Выдать подписку", callback_data=f"a:u:{user_id}:grant")
    b.button(text="❌ Отменить подписку", callback_data=f"a:u:{user_id}:cancel_sub")
    b.button(text="🪙 Начислить кредиты", callback_data=f"a:u:{user_id}:credits")
    b.button(text="🪙 Списать кредиты", callback_data=f"a:u:{user_id}:debit")
    b.button(text="⚡ Сбросить лимиты", callback_data=f"a:u:{user_id}:reset_limits")
    b.button(text="✉️ Отправить сообщение", callback_data=f"a:u:{user_id}:message")
    b.button(text="⚠️ Выдать предупреждение", callback_data=f"a:u:{user_id}:warn")
    if blocked:
        b.button(text="✅ Разблокировать", callback_data=f"a:u:{user_id}:unblock")
    else:
        b.button(text="🚫 Заблокировать", callback_data=f"a:u:{user_id}:block")
    b.button(text="⬅️ К списку", callback_data="a:users:0")
    b.adjust(2, 2, 1, 1, 1, 1)
    return b.as_markup()


def grant_plan_kb(user_id: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for plan in ("trial", "premium", "pro"):
        b.button(
            text=f"Выдать {plan.upper()} на 30 дней",
            callback_data=f"a:u:{user_id}:grant:{plan}",
        )
    b.button(text="⬅️ Назад", callback_data=f"a:u:{user_id}")
    b.adjust(1, 1, 1, 1)
    return b.as_markup()


def block_duration_kb(user_id: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for hours, label in (
        (1, "1 час"), (24, "24 часа"), (72, "3 дня"),
        (168, "7 дней"), (720, "30 дней"), (-1, "Навсегда"),
    ):
        b.button(text=label, callback_data=f"a:u:{user_id}:block:{hours}")
    b.button(text="⬅️ Назад", callback_data=f"a:u:{user_id}")
    b.adjust(2, 2, 2, 1)
    return b.as_markup()


def credits_action_kb(user_id: int, action: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for amount in (1000, 5000, 10000, 50000):
        b.button(
            text=f"{amount:,}".replace(",", " ") + " NC",
            callback_data=f"a:u:{user_id}:{action}:{amount}",
        )
    b.button(text="⬅️ Назад", callback_data=f"a:u:{user_id}")
    b.adjust(2, 2, 1)
    return b.as_markup()


def tickets_kb(
    tickets: list[tuple[int, str, str]], page: int, total_pages: int
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for number, label, status in tickets:
        b.button(text=f"№{number} · {label}", callback_data=f"a:t:{number}")
    nav = []
    if page > 0:
        nav.append(("⬅️", f"a:tickets:{page - 1}"))
    if page < total_pages - 1:
        nav.append(("➡️", f"a:tickets:{page + 1}"))
    for text, data in nav:
        b.button(text=text, callback_data=data)
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(1, 1, 2, 1)
    return b.as_markup()


def ticket_admin_kb(number: int, status: str, assigned: bool) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if status in {"new", "transferred"}:
        b.button(text="✅ Принять заявку", callback_data=f"a:t:{number}:accept")
    b.button(text="👤 Профиль пользователя", callback_data=f"a:t:{number}:profile")
    b.button(text="📎 Посмотреть вложения", callback_data=f"a:t:{number}:files")
    b.button(text="✉️ Ответить", callback_data=f"a:t:{number}:reply")
    b.button(text="🔄 Передать сотруднику", callback_data=f"a:t:{number}:transfer")
    b.button(text="📝 Внутренняя заметка", callback_data=f"a:t:{number}:note")
    b.button(text="❌ Отклонить", callback_data=f"a:t:{number}:reject")
    b.button(text="✅ Решить и закрыть", callback_data=f"a:t:{number}:resolve")
    b.button(text="⬅️ К списку", callback_data="a:tickets:0")
    b.adjust(1, 2, 2, 2, 1, 1)
    return b.as_markup()


def api_list_kb(providers: list[tuple[int, str, str]], page: int, total_pages: int) -> InlineKeyboardMarkup:
    """providers: (id, display, status)."""
    b = InlineKeyboardBuilder()
    for pid, display, status in providers:
        mark = {"ok": "🟢", "error": "🔴", "unconfigured": "⚪"}.get(status, "⚪")
        b.button(text=f"{mark} {display}", callback_data=f"a:api:{pid}")
    nav = []
    if page > 0:
        nav.append(("⬅️", f"a:api:p:{page - 1}"))
    if page < total_pages - 1:
        nav.append(("➡️", f"a:api:p:{page + 1}"))
    for text, data in nav:
        b.button(text=text, callback_data=data)
    b.button(text="🧪 Проверить все", callback_data="a:api_all")
    b.button(text="➕ Добавить подключение", callback_data="a:api_add")
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(1, 1, 2, 1, 1, 1)
    return b.as_markup()


def provider_kb(provider_id: int, enabled: bool, polza: bool = False) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🧪 Проверить подключение", callback_data=f"a:api:{provider_id}:test")
    b.button(
        text="⏸ Отключить" if enabled else "▶️ Включить",
        callback_data=f"a:api:{provider_id}:toggle",
    )
    if polza:
        b.button(text="🔑 Ввести ключ и подключить модели", callback_data=f"a:api:{provider_id}:polza_key")
        b.button(text="🔄 Обновить каталог Polza", callback_data=f"a:api:{provider_id}:polza_sync")
    b.button(text="🤖 Модели провайдера", callback_data=f"a:api:{provider_id}:models")
    b.button(text="🗑 Удалить", callback_data=f"a:api:{provider_id}:del")
    b.button(text="⬅️ К реестру", callback_data="a:api")
    b.adjust(1)
    return b.as_markup()


def models_admin_kb(
    models: list[tuple[int, str, str]], page: int, total_pages: int, order: str = "default"
) -> InlineKeyboardMarkup:
    """models: (id, display, status)."""
    b = InlineKeyboardBuilder()
    for mid, display, status in models:
        mark = {"ok": "🟢", "configured": "✅", "down": "🔴", "quota": "🟠", "unconfigured": "⚪"}.get(status, "⚪")
        b.button(text=f"{mark} {display}", callback_data=f"a:m:{mid}")
    nav = []
    if page > 0:
        nav.append(("⬅️", f"a:models:{page - 1}:{order}"))
    if page < total_pages - 1:
        nav.append(("➡️", f"a:models:{page + 1}:{order}"))
    for text, data in nav:
        b.button(text=text, callback_data=data)
    for label, sort in (("↕️ По умолчанию", "default"), ("🔤 Название", "name"), ("📥 Цена входа", "input"), ("📤 Цена выхода", "output")):
        b.button(text=label, callback_data=f"a:models:0:{sort}")
    b.button(text="➕ Добавить модель", callback_data="a:m_add")
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(1)
    return b.as_markup()


def model_kb(model_id: int, enabled: bool, is_default: bool) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🧪 Проверить", callback_data=f"a:m:{model_id}:test")
    b.button(
        text="⏸ Отключить" if enabled else "▶️ Включить",
        callback_data=f"a:m:{model_id}:toggle",
    )
    if not is_default:
        b.button(text="⭐ Сделать моделью по умолчанию", callback_data=f"a:m:{model_id}:default")
    b.button(text="🪙 Цена в NC за 1000 токенов", callback_data=f"a:m:{model_id}:nc_rate")
    b.button(text="🔒 Только платные тарифы", callback_data=f"a:m:{model_id}:paid_only")
    b.button(text="🆓 Разрешить FREE", callback_data=f"a:m:{model_id}:allow_free")
    b.button(text="🗑 Удалить", callback_data=f"a:m:{model_id}:del")
    b.button(text="⬅️ К списку", callback_data="a:models:0")
    b.adjust(1, 1, 1, 2, 1, 1)
    return b.as_markup()


def limits_kb() -> InlineKeyboardMarkup:
    from app.database.models import Plan

    b = InlineKeyboardBuilder()
    for plan in Plan:
        b.button(
            text=f"🎛 {plan.value.upper()}",
            callback_data=f"a:limits:{plan.value}",
        )
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(2, 2, 1, 1)
    return b.as_markup()


def limit_values_kb(plan: str) -> InlineKeyboardMarkup:
    from app.services.limits import CATEGORY_LABELS

    b = InlineKeyboardBuilder()
    for cat, label in CATEGORY_LABELS.items():
        b.button(text=label, callback_data=f"a:limits:{plan}:{cat}")
    b.button(text="⬅️ Назад", callback_data="a:limits")
    b.adjust(2, 2, 2, 2)
    return b.as_markup()


def broadcast_audience_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for key, label in (
        ("all", "Все пользователи"),
        ("free", "Только FREE"),
        ("trial", "Только TRIAL"),
        ("premium", "Только PREMIUM"),
        ("pro", "Только PRO"),
        ("active", "Активные за 7 дней"),
        ("expired", "С истёкшей подпиской"),
    ):
        b.button(text=label, callback_data=f"a:bcast:{key}")
    b.button(text="❌ Отмена", callback_data="a:dash")
    b.adjust(1)
    return b.as_markup()


def broadcast_confirm_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="✅ Отправить", callback_data="a:bcast_send")
    b.button(text="❌ Отмена", callback_data="a:bcast_cancel")
    b.adjust(1, 1)
    return b.as_markup()


def settings_admin_kb(
    payments: bool, promo: bool
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(
        text="⏸ Отключить оплату" if payments else "▶️ Включить оплату",
        callback_data="a:payments_off" if payments else "a:payments_on",
    )
    b.button(
        text=f"🎁 Пробный TRIAL: {'вкл' if promo else 'выкл'}",
        callback_data="a:set_promo",
    )
    b.button(text="🧹 Автоудаление сообщений бота", callback_data="a:set_autodelete")
    b.button(text="💵 Бюджеты", callback_data="a:set_budgets")
    b.button(text="💱 Курс Stars→USD", callback_data="a:set_rate")
    b.button(text="👁 Предпросмотр тарифа", callback_data="a:preview")
    b.button(text="🛡 Безопасность", callback_data="a:security")
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(1)
    return b.as_markup()


def preview_kb(current: str | None) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for plan in ("free", "trial", "premium", "pro", "owner"):
        mark = "✅ " if current == plan else ""
        b.button(text=f"{mark}{plan.upper()}", callback_data=f"a:preview:{plan}")
    b.button(text="🔁 Сбросить предпросмотр", callback_data="a:preview:reset")
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(2, 2, 1, 1, 1)
    return b.as_markup()


def finance_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="📅 За сегодня", callback_data="a:fin:day")
    b.button(text="🗓 За неделю", callback_data="a:fin:week")
    b.button(text="📆 За месяц", callback_data="a:fin:month")
    b.button(text="♾ За всё время", callback_data="a:fin:all")
    b.button(text="📤 Экспорт CSV", callback_data="a:fin:export")
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(2, 2, 1, 1)
    return b.as_markup()


def subs_stats_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="📅 Сегодня", callback_data="a:subs:day")
    b.button(text="🗓 Неделя", callback_data="a:subs:week")
    b.button(text="📆 Месяц", callback_data="a:subs:month")
    b.button(text="♾ Всё время", callback_data="a:subs:all")
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(2, 2, 1)
    return b.as_markup()


def credits_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🪙 Начислить пользователю", callback_data="a:credits:grant")
    b.button(text="🪙 История операций", callback_data="a:credits:log")
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(1, 1, 1)
    return b.as_markup()


def security_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="👥 С заблокированными", callback_data="a:users:0:blocked")
    b.button(text="📜 Журнал действий", callback_data="a:logs:0")
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(1, 1, 1)
    return b.as_markup()


def promo_kb(items: list[tuple[int, str, str, bool]], page: int = 0, pages: int = 1) -> InlineKeyboardMarkup:
    """items: (id, code, plan, enabled)."""
    b = InlineKeyboardBuilder()
    for pid, code, plan, enabled in items:
        mark = "✅" if enabled else "⏸"
        b.button(text=f"{mark} {code} · {plan.upper()}", callback_data=f"a:promo:{pid}")
    if page > 0:
        b.button(text="⬅️ Предыдущая", callback_data=f"a:promopage:{page - 1}")
    if page + 1 < pages:
        b.button(text="Следующая ➡️", callback_data=f"a:promopage:{page + 1}")
    b.button(text="➕ Создать промокод", callback_data="a:promo_add")
    b.button(text="⬅️ К панели", callback_data="a:dash")
    b.adjust(1)
    return b.as_markup()


def promo_card_kb(promo_id: int, enabled: bool) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(
        text="⏸ Отключить" if enabled else "▶️ Включить",
        callback_data=f"a:promo:{promo_id}:toggle",
    )
    b.button(text="🗑 Удалить", callback_data=f"a:promo:{promo_id}:del")
    b.button(text="⬅️ К списку", callback_data="a:promo")
    b.adjust(1, 1, 1)
    return b.as_markup()


def quick_checks_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for text, data in (
        ('🤖 Отдельная текстовая ИИ-модель', 'qc:models:0'),
        ('🎨 Изображения', 'qc:section:image'), ('🎬 Видео', 'qc:section:video'),
        ('🎵 Музыка', 'qc:section:music'), ('🔊 Звуки', 'qc:section:sounds'),
        ('🧊 3D', 'qc:section:model3d'), ('🎙 Голос', 'qc:section:voice'),
        ('⬅️ К панели', 'a:dash'),
    ):
        b.button(text=text, callback_data=data)
    b.adjust(1)
    return b.as_markup()
