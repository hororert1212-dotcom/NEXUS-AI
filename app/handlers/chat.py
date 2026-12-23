"""AI-чат: текстовые диалоги, выбор моделей, история, повтор."""

from __future__ import annotations

import logging
from html import escape
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.filters.state import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.ai import history as history_service
from app.ai import registry, router as ai_router
from app.config import Settings
from app.database.models import User
from app.keyboards.user import chat_kb, dialogs_list_kb, length_kb, memory_kb, models_list_kb
from app.services import chat_service
from app.states import ModelSearchStates
from app.utils.text import split_message
from app.services.message_cleanup import preserve_ai_response
from app.services.interface_language import language as interface_language
from app.services.display_currency import format_charge as format_display_charge
from app.utils.request_progress import STREAM_PART_LIMIT, run_with_progress

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="chat")

PAGE_SIZE = 8

# Длина ответа по умолчанию
LENGTH_TOKENS = {"short": 700, "medium": 2048, "long": 4096}
_user_length: dict[int, str] = {}

CHAT_HINT = (
    "💬 <b>Чат с ИИ</b>\n\n"
    "Напишите сообщение — модель ответит в этом диалоге.\n"
    "Стоимость зависит от модели и объёма запроса; расходуются NC.\n\n"
    "🤖 Выберите модель или оставьте AUTO.\n"
    "🧠 В настройке памяти можно отключить передачу истории.\n"
    "➕ /new — новый диалог · /models — список моделей"
)


CHAT_HINT_TRANSLATIONS = {
    'en': ("💬 <b>AI chat</b>\n\nSend a message and the model will reply in this chat.\n"
           "Requests use NC; cost depends on the model and request size.\n\n"
           "🤖 Choose a model or keep AUTO.\n🧠 You can disable sending history in memory settings.\n"
           "➕ /new — new chat · /models — model list"),
    'kk': ("💬 <b>ЖИ чаты</b>\n\nХабарлама жіберіңіз — модель осы диалогта жауап береді.\n"
           "Сұрауларға NC жұмсалады; құны модель мен сұрау көлеміне байланысты.\n\n"
           "🤖 Модель таңдаңыз немесе AUTO қалдырыңыз.\n🧠 Жады баптауларында тарихты жіберуді өшіруге болады.\n"
           "➕ /new — жаңа диалог · /models — модельдер тізімі"),
}


async def _send_ai_answer(
    message: Message,
    outcome: chat_service.ChatOutcome,
    user: User,
    session=None,
) -> None:
    """Отправляет ответ ИИ (с разбиением) и футер со статусом."""
    if not outcome.ok:
        await message.answer(outcome.user_error or "Ошибка запроса.")
        return

    parts = split_message(outcome.text, limit=STREAM_PART_LIMIT) if outcome.first_part_delivered else split_message(outcome.text)
    for part in parts[1:] if outcome.first_part_delivered else parts:
        with preserve_ai_response():
            await message.answer(part, parse_mode=None)

    footer = f"🤖 {outcome.model.display_name if outcome.model else '—'}"
    from app.services.display_currency import format_charge
    cost = await format_charge(session, user.telegram_id, outcome.credits_spent) if session is not None else f"−{outcome.credits_spent:g} NC"
    footer += f" · {cost}"
    if outcome.latency_ms:
        footer += f" · {outcome.latency_ms / 1000:.1f} c"
    if outcome.warnings:
        footer += "\nℹ️ " + "; ".join(outcome.warnings)
    label = outcome.model.slug if outcome.model else "AUTO"
    from app.services.interface_language import language
    lang = await language(session, user.telegram_id) if session is not None else 'ru'
    try:
        await message.answer(footer, reply_markup=chat_kb(label, lang))
    except Exception:  # noqa: BLE001
        await message.answer(footer)


async def _show_chat(
    event: Message | CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    model_label = "AUTO"
    if user.active_dialog_id:
        from app.database.models import Dialog

        dialog = await session.get(Dialog, user.active_dialog_id)
        if dialog is not None and dialog.model_slug:
            model_label = dialog.model_slug
    from app.services.interface_language import language
    lang = await language(session, user.telegram_id)
    markup = chat_kb(model_label, lang)
    hint = CHAT_HINT_TRANSLATIONS.get(lang, CHAT_HINT)
    if isinstance(event, CallbackQuery):
        try:
            await event.message.edit_text(hint, reply_markup=markup, parse_mode="HTML")
            await event.answer()
        except TelegramBadRequest as exc:
            if "not modified" not in str(exc).lower():
                await event.message.answer(hint, reply_markup=markup, parse_mode="HTML")
            await event.answer()
    else:
        await event.answer(hint, reply_markup=markup, parse_mode="HTML")


async def _finish_model_search(state: FSMContext | None) -> None:
    if state is not None and await state.get_state() == ModelSearchStates.waiting.state:
        await state.set_state(None)


@router.callback_query(F.data == "m:chat")
async def cb_chat(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext | None = None,
) -> None:
    await _finish_model_search(state)
    await _show_chat(callback, session, user, settings)


@router.callback_query(F.data.in_({"c:memory", "c:memory:on", "c:memory:off"}))
async def cb_personal_memory(callback: CallbackQuery, session: "AsyncSession", user: User) -> None:
    from app.services import personal_memory

    if callback.message.chat.type != "private":
        await callback.answer("Настройка доступна в личном чате с ботом.", show_alert=True)
        return
    if callback.data != "c:memory":
        await personal_memory.set_enabled(session, user.telegram_id, callback.data == "c:memory:on")
        await session.commit()
    active = await personal_memory.enabled(session, user.telegram_id)
    lang = await interface_language(session, user.telegram_id)
    if lang == 'en':
        text = (f"🧠 Private chat memory: {'on' if active else 'off'}.\n\n"
                "When memory is off, the model receives only the current text and the system instruction. "
                "The conversation is still saved in history; when memory is turned back on, it may be sent to the model again. "
                "Group settings are unaffected. Photos are processed without history.")
    elif lang == 'kk':
        text = (f"🧠 Жеке диалог жады: {'қосулы' if active else 'өшірулі'}.\n\n"
                "Жады өшірулі кезде модельге тек ағымдағы мәтін мен жүйелік нұсқау жіберіледі. "
                "Диалог тарихта сақтала береді; жады қайта қосылса, хабарламалар модельге қайта жіберілуі мүмкін. "
                "Топ баптауларына әсер етпейді. Фотолар тарихсыз өңделеді.")
    else:
        state = "включена" if active else "выключена"
        text = (f"🧠 Память личного диалога: {state}.\n\n"
                "Когда память выключена, модель получает только текущий текст и системную инструкцию. "
                "Переписка по-прежнему сохраняется в истории; при включении её сообщения снова могут передаваться модели. "
                "На групповые настройки это не влияет. Фото обрабатываются без истории.")
    markup = memory_kb(lang)
    editor = getattr(callback.message, 'edit_text', None)
    if callable(editor):
        try:
            await editor(text, reply_markup=markup, parse_mode=None)
        except TelegramBadRequest as exc:
            if 'not modified' not in str(exc).lower():
                await callback.message.answer(text, reply_markup=markup, parse_mode=None)
    else:
        await callback.message.answer(text, reply_markup=markup, parse_mode=None)
    await callback.answer()



@router.callback_query(F.data == "m:history")
async def cb_history(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    await _show_dialogs(callback, session, user, page=0)


# --------------------------------------------------------------- сообщения


@router.message(Command("new"))
@router.callback_query(F.data == "c:new")
async def cmd_new(
    event: Message | CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    dialog = await history_service.new_dialog(session, user)
    await session.commit()
    text = f"➕ Новый диалог создан (#{dialog.id}). Можете писать!"
    from app.services.interface_language import language
    lang = await language(session, user.telegram_id)
    if lang == 'en':
        text = f"➕ New chat created (#{dialog.id}). You can start writing!"
    elif lang == 'kk':
        text = f"➕ Жаңа диалог құрылды (#{dialog.id}). Жаза беріңіз!"
    markup = chat_kb(dialog.model_slug or "AUTO", lang)
    if isinstance(event, CallbackQuery):
        try:
            await event.message.edit_text(text, reply_markup=markup, parse_mode=None)
        except TelegramBadRequest as exc:
            if 'not modified' not in str(exc).lower():
                await event.message.answer(text, reply_markup=markup, parse_mode=None)
        await event.answer()
    else:
        await event.answer(text, reply_markup=markup, parse_mode=None)


@router.message(Command("models"))
async def cmd_models(message: Message, **kwargs) -> None:
    session = kwargs.get("session")
    user = kwargs.get("user")
    settings = kwargs.get("settings")
    state = kwargs.get("state")
    if state is not None:
        if await state.get_state() == ModelSearchStates.waiting.state:
            await state.set_state(None)
        await state.update_data(model_search_query="")
    await _show_models(message, session, user, settings, page=0)


@router.message(StateFilter(None), F.text & ~F.text.startswith("/"))
async def handle_text_message(
    message: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    """Главный обработчик текстовых запросов к ИИ."""
    if message.chat.type != "private":
        return  # в группах бот не отвечает без упоминания (защита от спама)

    # Состояния FSM других разделов должны обрабатываться раньше —
    # этот хендлер срабатывает только если FSM не активна
    text = (message.text or "").strip()
    if not text:
        return

    length = _user_length.get(user.telegram_id, "medium")
    max_tokens = LENGTH_TOKENS.get(length, settings.ai_default_max_tokens)

    # Индикатор «печатает...»
    try:
        await message.chat.typing()
    except Exception:  # noqa: BLE001
        pass

    preferred = await _current_model(session, user)
    outcome = await run_with_progress(
        message,
        lambda on_reserved, on_delta, on_estimate: chat_service.handle_text(
            session, user, settings, text, preferred_slug=preferred, require_preferred=bool(preferred),
            max_tokens=max_tokens, on_reserved=on_reserved, on_delta=on_delta, on_estimate=on_estimate,
        ),
        streaming=True,
        format_charge=lambda amount: format_display_charge(session, user.telegram_id, amount),
        lang=await interface_language(session, user.telegram_id),
    )
    await _send_ai_answer(message, outcome, user, session)


async def _current_model(session: "AsyncSession", user: User) -> str | None:
    if not user.active_dialog_id:
        return None
    from app.database.models import Dialog

    dialog = await session.get(Dialog, user.active_dialog_id)
    if dialog is None:
        return None
    # AUTO в диалоге — модель не навязываем
    return dialog.model_slug if dialog.model_slug else None


# --------------------------------------------------------------- модели


async def _show_models(
    event: Message | CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    page: int,
    order: str = "default",
    group: str = "all",
    query: str = "",
) -> None:
    from app.services.limits import effective_plan
    from app.ai.model_sort import SORT_LABELS, sort_entries, availability_rank, verified_working, top_popular_ids
    from app.ai.model_groups import GROUP_LABELS, groups_for_model, load_catalog_groups
    if order not in SORT_LABELS:
        order = "default"
    if group not in GROUP_LABELS:
        group = "all"
    query = query.strip()[:80]
    plan = effective_plan(user, settings).value
    entries = await ai_router.list_for_user(session, plan, settings)
    from app.ai.polza_catalog import load_popularity
    ranks, popularity_updated = await load_popularity(session)
    # Оцениваем доступность до фильтра, чтобы топ-20 не менялся при поиске или переключении группы.
    from app.ai.pricing import PricingConfigurationError, is_polza, model_credit_rate
    checked_entries = []
    for model, provider, usable, allowed in entries:
        if usable and is_polza(provider):
            try:
                await model_credit_rate(session, model)
            except PricingConfigurationError:
                usable = False
        if model.status == "quota":
            usable = False
        checked_entries.append((model, provider, usable, allowed))
    popular_ids = top_popular_ids(checked_entries, ranks)
    entries = checked_entries
    if query:
        needle = query.casefold()
        entries = [entry for entry in entries if needle in entry[0].display_name.casefold() or needle in entry[0].slug.casefold()]
    if group == "popular":
        entries = [entry for entry in entries if entry[0].id in popular_ids]
    elif group != "all":
        metadata = await load_catalog_groups(session)
        entries = [entry for entry in entries if group in groups_for_model(entry[0], metadata)]
    entries = await sort_entries(session, entries, settings, order)
    if order == "default":
        entries.sort(key=lambda entry: (ranks.get(entry[0].slug, len(ranks)), entry[0].display_name.casefold()))
    if order in ("input", "output"):
        # Сначала топ-20, затем остальные; в каждой части доступные идут по выбранной цене.
        entries.sort(key=lambda e: (e[0].id not in popular_ids, not e[2]))
    else:
        entries.sort(key=lambda e: (e[0].id not in popular_ids, availability_rank(e[0], e[2])))
    # (model, provider, usable, allowed)
    rows = [
        (m.id, m.display_name, usable, allowed, verified_working(m))
        for m, _p, usable, allowed in entries
    ]
    total_pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = rows[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    markup = models_list_kb(chunk, page, total_pages, order, group, bool(query), popular_ids)
    from app.ai.pricing import model_credit_rate
    from html import escape
    prices = []
    for model, _provider, _usable, _allowed in entries[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]:
        from app.ai.pricing import PolzaRate, PricingConfigurationError, polza_rates_per_thousand
        try:
            rate = await model_credit_rate(session, model)
        except PricingConfigurationError:
            prices.append(f"• {escape(model.display_name)}: тариф не настроен, запросы отключены")
            continue
        if isinstance(rate, PolzaRate):
            in_rate, out_rate = polza_rates_per_thousand(rate)
            label = f"{in_rate:.3f} / {out_rate:.3f} NC за 1000 входных / выходных"
        elif rate is not None:
            label = f"{rate:g} NC / 1000 входных и выходных токенов"
        else:
            in_rate = model.price_in / (1000 * settings.usd_per_credit)
            out_rate = model.price_out / (1000 * settings.usd_per_credit)
            label = f"{in_rate:g} / {out_rate:g} NC за 1000 входных / выходных"
        prices.append(f"• {escape(model.display_name)}: {label}")
    if not prices:
        prices.append("Модели не найдены. Если рейтинг ещё не загружен, обновите каталог Polza в админке." if group == "popular" and not popularity_updated else "По вашему запросу модели не найдены.")
    sort_label = "популярность по Polza" if order == "default" else SORT_LABELS[order]
    query_text = f" · поиск: <code>{escape(query)}</code>" if query else ""
    group_note = ""
    if group == "image":
        group_note = "\n🖼 Для Polza поддержка фото только заявлена в каталоге; обработка фото через Polza пока отключена. Генерация картинок здесь не подключена."
    elif group == "code":
        group_note = "\n💻 Группа определяется по данным каталога или названию модели; качество кода не проверялось."
    if order == "default":
        popularity_note = (f"Порядок популярности каталога Polza от {escape(popularity_updated)}; это не мировой рейтинг. Неизвестные модели — после известных."
                           if popularity_updated else "Рейтинг Polza не загружен: попросите администратора обновить каталог. Порядок без рейтинга — по названию.")
    elif order in ("input", "output"):
        popularity_note = ("Сначала топ-20 доступных по Polza, затем остальные; внутри каждой части — по выбранной цене."
                           if popularity_updated else "Рейтинг Polza не загружен: сортировка только по цене. Обновите каталог в админке.")
    else:
        popularity_note = "Сначала топ-20 доступных по Polza, затем остальные." if popularity_updated else "Рейтинг Polza не загружен: обновите каталог в админке."
    text = (
        f"🤖 <b>Выбор нейросети</b> · {GROUP_LABELS[group]} · {sort_label}{query_text}\n"
        f"Найдено: {len(entries)} · страница {page + 1}/{total_pages}{group_note}\n"
        f"{popularity_note}\n\n"
        "⭐ — топ-20 доступных по Polza; 🟢 — ранее ответила или проверена, ✅ — настроена, но не проверена, 🔒 — не входит в тариф, ⚙️ — недоступна.\n"
        "Все модели расходуют NC. AUTO сам выбирает модель и её тариф.\n"
        "Если провайдер не передал расход, используется приблизительная оценка.\n\n"
        + "\n".join(prices)
    )
    if isinstance(event, CallbackQuery):
        try:
            await event.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
            await event.answer()
        except TelegramBadRequest as exc:
            if "not modified" not in str(exc).lower():
                await event.message.answer(text, reply_markup=markup, parse_mode="HTML")
            await event.answer()
    else:
        await event.answer(text, reply_markup=markup, parse_mode="HTML")


@router.callback_query(F.data.startswith("c:models:"))
async def cb_models_page(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    parts = callback.data.split(":")
    page = int(parts[2]) if parts[2].isdigit() else 0
    order = parts[3] if len(parts) > 3 else "default"
    group = parts[4] if len(parts) > 4 else "all"
    if await state.get_state() == ModelSearchStates.waiting.state:
        await state.set_state(None)
    data = await state.get_data()
    await _show_models(callback, session, user, settings, page, order, group, data.get("model_search_query", ""))


@router.callback_query(F.data.startswith("c:model_search:"))
async def cb_model_search(callback: CallbackQuery, state: FSMContext) -> None:
    if callback.message.chat.type != "private":
        await callback.answer("Поиск доступен в личном чате", show_alert=True)
        return
    current = await state.get_state()
    if current is not None and current != ModelSearchStates.waiting.state:
        await callback.answer("Сначала завершите текущее действие или используйте /cancel", show_alert=True)
        return
    parts = callback.data.split(":")
    from app.ai.model_sort import SORT_LABELS
    from app.ai.model_groups import GROUP_LABELS
    order = parts[2] if len(parts) > 2 and parts[2] in SORT_LABELS else "default"
    group = parts[3] if len(parts) > 3 and parts[3] in GROUP_LABELS else "all"
    await state.update_data(model_search_order=order, model_search_group=group)
    await state.set_state(ModelSearchStates.waiting)
    await callback.answer()
    await callback.message.answer("🔎 Введите название модели или часть ID. Для отмены — /cancel.")


@router.message(ModelSearchStates.waiting, F.text & ~F.text.startswith("/"))
async def on_model_search(message: Message, state: FSMContext, session: "AsyncSession", user: User, settings: Settings) -> None:
    query = (message.text or "").strip()
    if not query or len(query) > 80:
        await message.answer("Введите от 1 до 80 символов или /cancel.")
        return
    data = await state.get_data()
    await state.update_data(model_search_query=query)
    await state.set_state(None)
    await _show_models(message, session, user, settings, 0, data.get("model_search_order", "default"), data.get("model_search_group", "all"), query)


@router.callback_query(F.data.startswith("c:model_reset:"))
async def cb_model_reset(callback: CallbackQuery, state: FSMContext, session: "AsyncSession", user: User, settings: Settings) -> None:
    parts = callback.data.split(":")
    order = parts[2] if len(parts) > 2 else "default"
    group = parts[3] if len(parts) > 3 else "all"
    await state.update_data(model_search_query="")
    if await state.get_state() == ModelSearchStates.waiting.state:
        await state.set_state(None)
    await _show_models(callback, session, user, settings, 0, order, group)


@router.callback_query(F.data.startswith("c:pick:") | F.data.startswith("c:pickid:"))
async def cb_pick_model(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext | None = None,
) -> None:
    value = callback.data.split(":", 2)[2]
    from app.services.limits import effective_plan

    plan = effective_plan(user, settings).value
    if callback.data.startswith("c:pickid:"):
        from app.database.models import AIModel, Provider
        model = await session.get(AIModel, int(value)) if value.isdigit() else None
        provider = await session.get(Provider, model.provider_id) if model else None
    else:
        model, provider = await registry.get_model(session, value)
    if model is None or provider is None:
        await callback.answer("Модель не найдена", show_alert=True)
        return
    try:
        registry.ensure_access(model, plan)
    except registry.ModelAccessError as exc:
        await callback.answer(exc.reason, show_alert=True)
        return
    from app.ai.pricing import is_polza, model_credit_rate, PricingConfigurationError
    if is_polza(provider):
        try:
            await model_credit_rate(session, model)
        except PricingConfigurationError:
            await callback.answer("Тариф Polza не настроен", show_alert=True)
            return
    if not registry.model_usable(model, provider, settings):
        await callback.answer(
            "Модель не настроена (нет ключа провайдера)", show_alert=True
        )
        return

    await _finish_model_search(state)
    dialog = await history_service.get_or_create_active(session, user)
    dialog.model_slug = model.slug
    await session.commit()
    await callback.answer(f"Модель: {model.display_name}", show_alert=False)
    await _show_chat(callback, session, user, settings)


@router.callback_query(F.data == "c:auto")
async def cb_auto_model(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext | None = None,
) -> None:
    await _finish_model_search(state)
    dialog = await history_service.get_or_create_active(session, user)
    dialog.model_slug = None
    await session.commit()
    await callback.answer("AUTO-выбор включён", show_alert=False)
    await _show_chat(callback, session, user, settings)


# --------------------------------------------------------------- диалоги


async def _show_dialogs(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    page: int,
) -> None:
    from app.database.repositories import dialogs as dialogs_repo

    all_dialogs = await dialogs_repo.list_dialogs(session, user.telegram_id, limit=50)
    rows = [(d.id, d.title) for d in all_dialogs]
    total_pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = rows[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    markup = dialogs_list_kb(chunk, page, total_pages)
    text = "📁 <b>Мои диалоги</b>\n\nВыберите диалог или создайте новый."
    try:
        await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
        await callback.answer()
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc).lower():
            await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
        await callback.answer()


@router.callback_query(F.data.startswith("c:dialogs:"))
async def cb_dialogs_page(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
) -> None:
    page = int(callback.data.split(":")[2] or 0)
    await _show_dialogs(callback, session, user, page)


@router.callback_query(F.data.startswith("c:dialog:"))
async def cb_open_dialog(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    dialog_id = int(callback.data.split(":")[2])
    dialog = await history_service.switch_dialog(session, user, dialog_id)
    if dialog is None:
        await callback.answer("Диалог не найден", show_alert=True)
        return
    await session.commit()
    await callback.answer(f"Открыт: {dialog.title}", show_alert=False)

    # Показываем последние реплики
    from app.database.repositories import dialogs as dialogs_repo

    msgs = await dialogs_repo.get_history(session, dialog.id, limit=6)
    if not msgs:
        await callback.message.answer(
            "Диалог пуст — напишите первое сообщение.",
            reply_markup=chat_kb(dialog.model_slug or "AUTO"),
        )
        return
    header = f"💬 <b>{escape(dialog.title)}</b>\n\n"
    body = ""
    for m in msgs[-4:]:
        who = "Вы" if m.role == "user" else "🤖"
        snippet = m.content.replace("\n", " ")
        if len(snippet) > 300:
            snippet = snippet[:300] + "…"
        body += f"<b>{who}:</b> {escape(snippet)}\n\n"
    await callback.message.answer(
        header + body, reply_markup=chat_kb(dialog.model_slug or "AUTO"), parse_mode="HTML"
    )


# --------------------------------------------------------------- повтор/длина


@router.callback_query(F.data == "c:regen")
async def cb_regen(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    """Повторная генерация последнего ответа."""
    from app.database.repositories import dialogs as dialogs_repo

    dialog = await history_service.get_or_create_active(session, user)
    msgs = await dialogs_repo.get_history(session, dialog.id, limit=10)
    # Ищем последний обмен: user -> assistant
    last_user = None
    last_assistant_id = None
    for m in reversed(msgs):
        if last_assistant_id is None and m.role == "assistant":
            last_assistant_id = m.id
            continue
        if m.role == "user":
            last_user = m
            break
    if last_user is None:
        await callback.answer("Нет сообщения для повтора", show_alert=True)
        return
    # Удаляем последний ответ ассистента, чтобы не дублировать историю
    if last_assistant_id is not None:
        from sqlalchemy import delete

        from app.database.models import DialogMessage

        await session.execute(
            delete(DialogMessage).where(DialogMessage.id == last_assistant_id)
        )
        await session.commit()

    await callback.answer("Повторяю генерацию…")
    length = _user_length.get(user.telegram_id, "medium")
    preferred = await _current_model(session, user)
    outcome = await run_with_progress(
        callback.message,
        lambda on_reserved, on_delta, on_estimate: chat_service.handle_text(
            session, user, settings, last_user.content,
            preferred_slug=preferred, require_preferred=bool(preferred),
            max_tokens=LENGTH_TOKENS.get(length, settings.ai_default_max_tokens),
            on_reserved=on_reserved, on_delta=on_delta, on_estimate=on_estimate,
        ),
        streaming=True,
        format_charge=lambda amount: format_display_charge(session, user.telegram_id, amount),
        lang=await interface_language(session, user.telegram_id),
    )
    if not outcome.ok:
        await callback.message.answer(outcome.user_error or "Ошибка.")
        return
    parts = split_message(outcome.text, limit=STREAM_PART_LIMIT) if outcome.first_part_delivered else split_message(outcome.text)
    for part in parts[1:] if outcome.first_part_delivered else parts:
        with preserve_ai_response():
            await callback.message.answer(part, parse_mode=None)
    cost = await format_display_charge(session, user.telegram_id, outcome.credits_spent)
    footer = f"🤖 {outcome.model.display_name if outcome.model else '—'} · 🔁 · {cost}"
    if outcome.latency_ms:
        footer += f" · {outcome.latency_ms / 1000:.1f} c"
    if outcome.warnings:
        footer += "\nℹ️ " + "; ".join(outcome.warnings)
    from app.services.interface_language import language
    lang = await language(session, user.telegram_id)
    await callback.message.answer(footer, reply_markup=chat_kb(outcome.model.slug if outcome.model else "AUTO", lang))


@router.callback_query(F.data == "c:lenmenu")
async def cb_lenmenu(callback: CallbackQuery, user: User) -> None:
    current = _user_length.get(user.telegram_id, "medium")
    await callback.message.edit_text(
        "📏 <b>Длина ответа</b>\n\nВыберите желаемую подробность ответов.",
        reply_markup=length_kb(current),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("c:len:"))
async def cb_len(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    length = callback.data.split(":")[2]
    if length not in LENGTH_TOKENS:
        await callback.answer("Недопустимое значение", show_alert=True)
        return
    _user_length[user.telegram_id] = length
    await callback.answer(f"Длина ответа: {length}", show_alert=False)
    await _show_chat(callback, session, user, settings)


@router.callback_query(F.data == "c:hist")
async def cb_hist(callback: CallbackQuery, session, user) -> None:  # noqa: ANN001
    from app.database.repositories import dialogs as dialogs_repo

    dialog = await history_service.get_or_create_active(session, user)
    msgs = await dialogs_repo.get_history(session, dialog.id, limit=20)
    if not msgs:
        await callback.answer("История пуста", show_alert=True)
        return
    lines = []
    for m in msgs:
        who = "Вы" if m.role == "user" else "ИИ"
        lines.append(f"<b>{who}:</b> {m.content[:500]}")
    text = "📜 <b>История диалога</b>\n\n" + "\n\n".join(lines[-10:])
    try:
        await callback.message.edit_text(text, reply_markup=chat_kb("AUTO"))
    except TelegramBadRequest:
        await callback.message.answer(text, reply_markup=chat_kb("AUTO"))
    await callback.answer()
