"""Клавиатуры пользовательских разделов."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.keyboards.common import back, home


def profile_kb(lang: str = 'ru') -> InlineKeyboardMarkup:
    labels = {
        'ru': ('📊 Статистика', '🧾 История покупок', '🔔 Уведомления', '📢 Рассылка: вкл/выкл', '🗑 Удалить мои данные', '⬅️ Назад'),
        'en': ('📊 Statistics', '🧾 Purchase history', '🔔 Notifications', '📢 Broadcasts: on/off', '🗑 Delete my data', '⬅️ Back'),
        'kk': ('📊 Статистика', '🧾 Сатып алу тарихы', '🔔 Ескертулер', '📢 Хабарламалар: қосу/өшіру', '🗑 Деректерімді өшіру', '⬅️ Артқа'),
    }.get(lang, ('📊 Статистика', '🧾 История покупок', '🔔 Уведомления', '📢 Рассылка: вкл/выкл', '🗑 Удалить мои данные', '⬅️ Назад'))
    b = InlineKeyboardBuilder()
    for text, data in zip(labels, ('p:stats', 'p:purchases', 'p:notify', 'p:mute', 'p:deldata', 'm:menu')):
        b.button(text=text, callback_data=data)
    b.adjust(2, 2, 1, 1)
    return b.as_markup()


def notify_kb(notify_limits: bool) -> InlineKeyboardMarkup:
    state = "✅" if notify_limits else "❌"
    b = InlineKeyboardBuilder()
    b.button(
        text=f"Восстановление лимитов: {state}",
        callback_data="p:notify_toggle",
    )
    b.button(text="⬅️ Назад", callback_data="m:profile")
    b.adjust(1, 1)
    return b.as_markup()


def delete_data_kb(stage: int = 1) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if stage == 1:
        b.button(
            text="⚠️ Да, удалить историю диалогов",
            callback_data="p:deldata_do",
        )
        b.button(text="Отмена", callback_data="m:profile")
    else:
        b.button(text="🏠 Главное меню", callback_data="m:menu")
    b.adjust(1, 1)
    return b.as_markup()


def subscriptions_kb(
    trial_available: bool, payments_enabled: bool, promo_active: bool = True, lang: str = 'ru'
) -> InlineKeyboardMarkup:
    titles = {
        'ru': ('📋 Сравнить тарифы', '🎁 TRIAL — 9 ⭐ (7 дней)', '🪙 Купить NC от 1 ⭐', '💎 PREMIUM — покупка', '👑 PRO — покупка', '🎟 Активировать промокод', '⬅️ Назад'),
        'en': ('📋 Compare plans', '🎁 TRIAL — 9 ⭐ (7 days)', '🪙 Buy NC from 1 ⭐', '💎 Buy PREMIUM', '👑 Buy PRO', '🎟 Redeem promo code', '⬅️ Back'),
        'kk': ('📋 Жазылымдарды салыстыру', '🎁 TRIAL — 9 ⭐ (7 күн)', '🪙 NC сатып алу: 1 ⭐ бастап', '💎 PREMIUM сатып алу', '👑 PRO сатып алу', '🎟 Промокодты іске қосу', '⬅️ Артқа'),
    }
    compare, trial, credits, premium, pro, promo, back = titles.get(lang, titles['ru'])
    b = InlineKeyboardBuilder()
    b.button(text=compare, callback_data="s:plans")
    if trial_available:
        b.button(text=trial, callback_data="s:buy:trial")
    b.button(text=credits, callback_data="s:buy_credits")
    b.button(text=premium, callback_data="s:buy:premium")
    b.button(text=pro, callback_data="s:buy:pro")
    if promo_active:
        b.button(text=promo, callback_data="s:promo")
    b.button(text=back, callback_data="m:menu")
    b.adjust(1, 2, 1, 1, 1)
    return b.as_markup()


def plans_kb(payments_enabled: bool, lang: str = 'ru') -> InlineKeyboardMarkup:
    titles = {
        'ru': ('🎁 Купить TRIAL 9 ⭐', '💎 Купить PREMIUM', '👑 Купить PRO', '⬅️ Назад'),
        'en': ('🎁 Buy TRIAL 9 ⭐', '💎 Buy PREMIUM', '👑 Buy PRO', '⬅️ Back'),
        'kk': ('🎁 TRIAL сатып алу 9 ⭐', '💎 PREMIUM сатып алу', '👑 PRO сатып алу', '⬅️ Артқа'),
    }
    trial, premium, pro, back = titles.get(lang, titles['ru'])
    b = InlineKeyboardBuilder()
    if payments_enabled:
        b.button(text=trial, callback_data="s:buy:trial")
        b.button(text=premium, callback_data="s:buy:premium")
        b.button(text=pro, callback_data="s:buy:pro")
    b.button(text=back, callback_data="m:subs")
    b.adjust(1, 1, 1, 1) if payments_enabled else b.adjust(1)
    return b.as_markup()


def chat_kb(model_label: str = "AUTO", lang: str = 'ru') -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    label = model_label if len(model_label) <= 36 else model_label[:35] + "…"
    titles = {
        'ru': ('Модель', 'Новый диалог', 'Мои диалоги', 'Повторить', 'Длина ответа', 'Память диалога', 'Меню'),
        'en': ('Model', 'New chat', 'My chats', 'Retry', 'Response length', 'Chat memory', 'Menu'),
        'kk': ('Модель', 'Жаңа диалог', 'Менің диалогтарым', 'Қайталау', 'Жауап ұзындығы', 'Диалог жады', 'Мәзір'),
    }.get(lang, ('Модель', 'Новый диалог', 'Мои диалоги', 'Повторить', 'Длина ответа', 'Память диалога', 'Меню'))
    model, new, dialogs, retry, length, memory, menu = titles
    for text, data in [(f'🤖 {model}: {label}', 'c:models:0'), (f'➕ {new}', 'c:new'),
                       (f'📜 {dialogs}', 'c:dialogs:0'), (f'🔁 {retry}', 'c:regen'),
                       (f'📏 {length}', 'c:lenmenu'), (f'🧠 {memory}', 'c:memory'),
                       ({'ru': '🎭 Персонажи', 'en': '🎭 Characters', 'kk': '🎭 Кейіпкерлер'}.get(lang, '🎭 Персонажи'), 'p:home'), (f'🏠 {menu}', 'm:menu')]:
        b.button(text=text, callback_data=data)
    b.adjust(1, 2, 2, 1, 1)
    return b.as_markup()


def memory_kb(lang: str = 'ru') -> InlineKeyboardMarkup:
    labels = {
        'ru': ('✅ Использовать память', '🚫 Не использовать память', '⬅️ Назад к чату'),
        'en': ('✅ Use memory', '🚫 Do not use memory', '⬅️ Back to chat'),
        'kk': ('✅ Жадыны пайдалану', '🚫 Жадыны пайдаланбау', '⬅️ Чатқа оралу'),
    }
    b = InlineKeyboardBuilder()
    for label, data in zip(labels.get(lang, labels['ru']), ('c:memory:on', 'c:memory:off', 'm:chat')):
        b.button(text=label, callback_data=data)
    b.adjust(1)
    return b.as_markup()


def models_list_kb(
    entries: list[tuple[int, str, bool, bool, bool]], page: int, total_pages: int, order: str = "default", group: str = "all", search_active: bool = False, popular_ids: set[int] | None = None
) -> InlineKeyboardMarkup:
    """entries: (id, название, доступна, тариф разрешён, проверена)."""
    b = InlineKeyboardBuilder()
    for model_id, display, usable, allowed, verified in entries:
        mark = ("🟢" if verified else "✅") if usable else ("🔒" if not allowed else "⚙️")
        star = "⭐ " if popular_ids and model_id in popular_ids else ""
        b.button(text=f"{mark} {star}{display}", callback_data=f"c:pickid:{model_id}")
    nav = []
    if page > 0:
        nav.append(("⬅️", f"c:models:{page - 1}:{order}:{group}"))
    if page < total_pages - 1:
        nav.append(("➡️", f"c:models:{page + 1}:{order}:{group}"))
    for text, data in nav:
        b.button(text=text, callback_data=data)
    for label, category in (("🌐 Все", "all"), ("⭐ Топ-20 популярных", "popular"), ("💬 Текст", "chat"), ("💻 Код", "code"), ("🖼 Изображения", "image")):
        b.button(text=label, callback_data=f"c:models:0:{order}:{category}")
    b.button(text="🔎 Поиск по названию", callback_data=f"c:model_search:{order}:{group}")
    if search_active:
        b.button(text="✖️ Сбросить поиск", callback_data=f"c:model_reset:{order}:{group}")
    for label, sort in (("⭐ Популярные по Polza", "default"), ("🔤 Название", "name"), ("📥 Цена входа", "input"), ("📤 Цена выхода", "output")):
        b.button(text=label, callback_data=f"c:models:0:{sort}:{group}")
    b.button(text="🤖 AUTO-выбор", callback_data="c:auto")
    b.button(text="⬅️ Назад", callback_data="m:chat")
    b.adjust(1)
    return b.as_markup()


def dialogs_list_kb(
    items: list[tuple[int, str]], page: int, total_pages: int
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for dialog_id, title in items:
        label = title if len(title) <= 32 else title[:31] + "…"
        b.button(text=f"💬 {label}", callback_data=f"c:dialog:{dialog_id}")
    nav = []
    if page > 0:
        nav.append(("⬅️", f"c:dialogs:{page - 1}"))
    if page < total_pages - 1:
        nav.append(("➡️", f"c:dialogs:{page + 1}"))
    for text, data in nav:
        b.button(text=text, callback_data=data)
    b.button(text="➕ Новый", callback_data="c:new")
    b.button(text="⬅️ Назад", callback_data="m:chat")
    b.adjust(1, 1, 2, 1, 1)
    return b.as_markup()


def length_kb(current: str = "medium") -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for key, label in (("short", "Короткий"), ("medium", "Средний"), ("long", "Длинный")):
        mark = "✅" if current == key else ""
        b.button(text=f"{mark} {label}", callback_data=f"c:len:{key}")
    b.button(text="⬅️ Назад", callback_data="m:chat")
    b.adjust(3, 1)
    return b.as_markup()


def photo_actions_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🔍 Проанализировать", callback_data="v:analyze")
    b.button(text="📝 Распознать текст", callback_data="v:ocr")
    b.button(text="🌐 Перевести текст", callback_data="v:translate")
    b.button(text="🧠 Объяснить содержание", callback_data="v:explain")
    b.button(text="🎨 Создать промпт", callback_data="v:prompt")
    b.button(text="✏️ Редактировать фото", callback_data="v:edit")
    b.button(text="🎬 Оживить фотографию", callback_data="v:animate")
    b.button(text="🧊 Превратить в 3D", callback_data="v:to3d")
    b.button(text="💬 Задать вопрос", callback_data="v:ask")
    b.button(text="🏠 Меню", callback_data="m:menu")
    b.adjust(1, 2, 2, 2, 2, 1, 1)
    return b.as_markup()


def doc_actions_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="📑 Краткое содержание", callback_data="doc:summary")
    b.button(text="❓ Ответы на вопросы", callback_data="doc:ask")
    b.button(text="🌐 Перевести", callback_data="doc:translate")
    b.button(text="📤 Извлечь текст", callback_data="doc:extract")
    b.button(text="🔎 Поиск информации", callback_data="doc:search")
    b.button(text="🏠 Меню", callback_data="m:menu")
    b.adjust(1, 2, 2, 1, 1)
    return b.as_markup()


def support_menu_kb(lang: str = 'ru') -> InlineKeyboardMarkup:
    from app.services.support_language import text
    b = InlineKeyboardBuilder()
    for label, callback in zip(text(lang, 'menu_buttons'), ('t:create', 't:list:0', 't:faq', 't:guide', 'm:menu')):
        b.button(text=label, callback_data=callback)
    b.adjust(1, 2, 1, 1)
    return b.as_markup()


def ticket_list_kb(
    items: list[tuple[int, str, str]], page: int, total_pages: int, lang: str = 'ru'
) -> InlineKeyboardMarkup:
    """items: (number, label, status)."""
    from app.services.support_language import text
    b = InlineKeyboardBuilder()
    for number, label, status in items:
        b.button(text=f"№{number} · {label}", callback_data=f"t:view:{number}")
    nav = []
    if page > 0:
        nav.append(("⬅️", f"t:list:{page - 1}"))
    if page < total_pages - 1:
        nav.append(("➡️", f"t:list:{page + 1}"))
    for text, data in nav:
        b.button(text=text, callback_data=data)
    b.button(text=text(lang, 'new'), callback_data="t:create")
    b.button(text=text(lang, 'back'), callback_data="m:support")
    b.adjust(1, 1, 2, 1, 1)
    return b.as_markup()


def ticket_view_kb(number: int, status: str, reopen: bool, can_rate: bool, lang: str = 'ru') -> InlineKeyboardMarkup:
    from app.services.support_language import text
    b = InlineKeyboardBuilder()
    if status not in {"closed", "rejected"}:
        b.button(text=text(lang, 'reply'), callback_data=f"t:reply:{number}")
        b.button(text=text(lang, 'close'), callback_data=f"t:close:{number}")
    if reopen:
        b.button(text=text(lang, 'reopen'), callback_data=f"t:reopen:{number}")
    if can_rate:
        for i in range(1, 6):
            b.button(text="⭐" * 1, callback_data=f"t:rate:{number}:{i}")
    b.button(text=text(lang, 'to_list'), callback_data="t:list:0")
    b.adjust(2, 1, 5, 1) if can_rate else b.adjust(2, 1, 1)
    return b.as_markup()


def category_kb(lang: str = 'ru') -> InlineKeyboardMarkup:
    from app.services.support_language import categories, text
    b = InlineKeyboardBuilder()
    for slug, label in categories(lang).items():
        b.button(text=label, callback_data=f"t:cat:{slug}")
    b.button(text=text(lang, 'cancel'), callback_data="t:cancel")
    b.adjust(1)
    return b.as_markup()


def settings_kb(mute: bool, notify: bool, lang: str = 'ru') -> InlineKeyboardMarkup:
    translations = {
        'ru': ('Рассылка', 'Лимиты', 'вкл', 'выкл', 'Язык', 'Валюта отображения', 'Модель по умолчанию в ЛС', 'Автоудаление в ЛС', 'Удалить сообщения бота в ЛС', 'В группах', 'Удалить мои данные', 'Назад'),
        'en': ('Broadcasts', 'Limits', 'on', 'off', 'Language', 'Display currency', 'Default private model', 'Private auto-delete', 'Delete bot messages', 'Groups', 'Delete my data', 'Back'),
        'kk': ('Хабарламалар', 'Лимиттер', 'қосулы', 'өшірулі', 'Тіл', 'Көрсету валютасы', 'Жеке чаттағы модель', 'Жеке чатта автоөшіру', 'Бот хабарламаларын өшіру', 'Топтарда', 'Деректерімді өшіру', 'Артқа'),
    }
    broadcast, limits, on, off, language, currency, model, cleanup, clear, groups, data, back = translations.get(lang, translations['ru'])
    b = InlineKeyboardBuilder()
    for text, target in [
        (f"📢 {broadcast}: {off if mute else on}", 'u:mute'),
        (f"🔔 {limits}: {on if notify else off}", 'u:notify'),
        (f'🌐 {language}', 'u:languages'), (f'💱 {currency}', 'u:currencies'),
        (f'🤖 {model}', 'u:default_models:0'), (f'🧹 {cleanup}', 'u:autodelete'),
        (f'🗑 {clear}', 'u:clear_bot'), (f'👥 {groups}', 'gp:home'),
        (f'🗑 {data}', 'u:deldata'), (f'⬅️ {back}', 'm:menu')]:
        b.button(text=text, callback_data=target)
    b.adjust(1)
    return b.as_markup()


def limits_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🔔 Уведомить о восстановлении", callback_data="u:notify")
    b.button(text="🏠 Меню", callback_data="m:menu")
    b.adjust(1, 1)
    return b.as_markup()


def voice_feature_kb(lang: str = 'ru') -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    check = {'ru': '🔎 Проверить модели в меню', 'en': '🔎 Check models in menu', 'kk': '🔎 Мәзірдегі модельдерді тексеру'}.get(lang, '🔎 Проверить модели в меню')
    home = {'ru': '🏠 Главное меню', 'en': '🏠 Main menu', 'kk': '🏠 Басты мәзір'}.get(lang, '🏠 Главное меню')
    b.button(text=check, callback_data='voice:check')
    b.button(text={'ru': '⬅️ Генерации', 'en': '⬅️ Generation', 'kk': '⬅️ Жасау'}.get(lang, '⬅️ Генерации'), callback_data='m:generate')
    b.button(text=home, callback_data='m:menu')
    b.adjust(1)
    return b.as_markup()


def planned_feature_kb(lang: str = 'ru') -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    label = {'ru': '🏠 Главное меню', 'en': '🏠 Main menu', 'kk': '🏠 Басты мәзір'}.get(lang, '🏠 Главное меню')
    b.button(text=label, callback_data="m:menu")
    return b.as_markup()
