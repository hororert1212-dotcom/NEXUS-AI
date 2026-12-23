"""🔑 Реестр API и 🤖 управление нейросетями."""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Optional

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.config import Settings
from app.core.permissions import Permission, has_permission
from app.database.models import AIModel, ModelStatus, Provider, User
from app.keyboards.admin import (
    back_to_dashboard,
    api_list_kb,
    model_kb,
    models_admin_kb,
    provider_kb,
)
from app.admin.common import admin_edit, ensure_admin, log_action, page_total
from app.ai import registry
from app.states import AdminStates

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="admin_providers")

PAGE_SIZE = 6


# ------------------------------------------------------------------ реестр API
# Формат callback: a:api (список), a:api:p:<page> (страница),
# a:api:<id>[:действие] (карточка подключения), a:api_add (FSM).


@router.callback_query(F.data.startswith("a:api") & (F.data != "a:api_key_skip"))
async def cb_api(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    parts = callback.data.split(":")

    # a:api_add — добавление подключения (FSM)
    if parts[1] == "api_add":
        await state.clear()
        await state.set_state(AdminStates.provider_name)
        await callback.answer()
        await callback.message.answer(
            "➕ <b>Новое подключение</b>\n\nШаг 1/3 — название (например, my-openai):"
        )
        return

    # a:api_all — проверить все подключения разом
    if parts[1] == "api_all":
        await callback.answer("Проверяю все подключения…")
        results = await registry.healthcheck_all(session, settings)
        await session.commit()
        marks = {"ok": "✅", "error": "❌", "unconfigured": "⚪"}
        lines = [
            f"{marks.get(status, '❓')} {name}: {err or 'работает'}"
            for name, status, err in results
        ]
        await callback.message.answer(
            "🧪 <b>Проверка подключений</b>\n"
            + ("\n".join(lines) if lines else "Нет включённых подключений.")
        )
        await _show_list(callback, session, user, settings, 0)
        return

    # a:api или a:api:p:<page> — список
    if parts[1] == "api" and (len(parts) == 2 or (len(parts) == 4 and parts[2] == "p" and parts[3].isdigit())):
        page = 0
        if len(parts) == 4:
            page = int(parts[3])
        await _show_list(callback, session, user, settings, page)
        return

    # a:api:<id>[:action]
    await _dispatch(callback, session, user, settings, state, parts)


async def _show_list(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    page: int,
) -> None:
    from sqlalchemy import select

    providers = list(
        (await session.execute(select(Provider).order_by(Provider.priority))).scalars()
    )
    from app.ai.pricing import is_polza
    providers = [provider for provider in providers if is_polza(provider)]
    total = len(providers)
    total_pages = page_total(total, PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = providers[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    rows = [(p.id, p.display_name, p.status) for p in chunk]
    text = (
        "🔑 <b>Реестр API</b>\n\n"
        "🟢 работает · 🔴 ошибка · ⚪ не настроена\n"
        "Ключи принадлежат владельцу и никогда не отображаются целиком.\n"
        f"Подключений: {total} · Страница {page + 1}/{total_pages}"
    )
    await admin_edit(callback, text, api_list_kb(rows, page, total_pages))


async def _dispatch(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
    parts: list,
) -> None:
    """Маршрутизация a:api:<id>[:action]."""
    try:
        if len(parts) < 3 or parts[0] != "a" or parts[1] != "api":
            raise ValueError
        provider_id = int(parts[2])
        if provider_id <= 0 or len(parts) > 4:
            raise ValueError
    except (IndexError, ValueError):
        await callback.answer("Неверное действие подключения", show_alert=True)
        return
    action = parts[3] if len(parts) > 3 else None

    provider = await session.get(Provider, provider_id)
    if provider is None:
        await callback.answer("Подключение не найдено", show_alert=True)
        return
    from app.services.polza_only import POLICY_KEY
    from app.services.settings_service import get_raw
    if provider.name != 'polza' and await get_raw(session, POLICY_KEY):
        await callback.answer('Старое подключение скрыто: используется только Polza.', show_alert=True)
        return

    if action is None:
        await _show_card(callback, session, user, settings, provider)
        return

    if action == "polza_key" and provider.name == "polza":
        if callback.message.chat.type != "private":
            await callback.answer("Откройте админку в личном чате с ботом", show_alert=True)
            return
        await state.clear()
        await state.update_data(polza_provider_id=provider.id)
        await state.set_state(AdminStates.polza_key)
        await callback.answer()
        await callback.message.answer("Отправьте ключ Polza только в этом личном чате. Бот попробует удалить сообщение. Ключ хранится в базе бота без шифрования — защитите базу и её резервные копии. /cancel — отмена.")
        return
    if action == "polza_sync" and provider.name == "polza":
        from app.ai.polza_catalog import CatalogError, fetch_catalog, sync_catalog, sync_summary, fetch_popularity, save_popularity
        await callback.answer("Обновляю каталог…")
        try:
            catalog = await fetch_catalog(registry.resolve_key(provider, settings) or "")
            try:
                popularity = await fetch_popularity()
            except CatalogError:
                popularity = None
            added, updated, skipped = await sync_catalog(session, provider, catalog, user.telegram_id)
            if popularity is not None:
                await save_popularity(session, popularity, user.telegram_id)
            await session.commit()
        except CatalogError:
            await callback.message.answer("Не удалось обновить каталог Polza. Проверьте ключ и соединение; запросы Polza без актуальной цены блокируются.")
            return
        popularity_note = ("Рейтинг популярности Polza обновлён." if popularity is not None
                           else "Рейтинг популярности не обновлён; сохранён предыдущий, если он был.")
        await callback.message.answer("Каталог Polza обновлён. " + sync_summary(added, updated, skipped)
                                      + "\n" + popularity_note + " Модели с неподдерживаемой тарификацией не добавляются.")
        return

    if action == "toggle":
        from app.services.polza_only import POLICY_KEY
        from app.services.settings_service import get_raw
        if provider.name != 'polza' and await get_raw(session, POLICY_KEY):
            await callback.answer('Сейчас выбран режим только Polza.', show_alert=True)
            return
        provider.enabled = not provider.enabled
        if not provider.enabled:
            provider.status = "disabled"
        elif registry.is_configured(provider, settings):
            provider.status = "unconfigured"  # проверится при тесте
        await log_action(
            session, user, settings, "provider_toggle", "provider",
            str(provider.id), f"enabled={provider.enabled}",
        )
        await session.commit()
        await callback.answer(
            "Включено" if provider.enabled else "Отключено", show_alert=True
        )
        await _show_card(callback, session, user, settings, provider)
        return

    if action == "test":
        if provider is None:
            await callback.answer("Не найдено", show_alert=True)
            return
        await callback.answer("Проверяю подключение…")
        health = await registry.healthcheck_one(session, provider, settings)
        await session.commit()
        if health.ok:
            await callback.message.answer(
                f"✅ {provider.display_name}: подключение работает.\n"
                f"Доступно моделей на endpoint: {len(health.models)}\n"
                f"Примеры: {', '.join(health.models[:5]) or '—'}"
            )
        else:
            await callback.message.answer(
                f"❌ {provider.display_name}: {health.error}\n"
                "(секреты скрыты)"
            )
        await _show_card(callback, session, user, settings, provider)
        return

    if action == "models" or (action and action.startswith("models_") and action[7:].isdigit()):
        page = int(action[7:]) if action != "models" else 0
        await _show_provider_models(callback, session, provider, settings, page)
        return

    if action == "del":
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="⚠️ Да, удалить", callback_data=f"a:api:{provider.id}:del_yes"
                    ),
                    InlineKeyboardButton(text="Отмена", callback_data="a:api"),
                ]
            ]
        )
        await callback.message.answer(
            f"Удалить подключение «{provider.display_name}» вместе с моделями?",
            reply_markup=kb,
        )
        await callback.answer()
        return

    if action == "del_yes":
        from sqlalchemy import delete

        await session.execute(
            delete(AIModel).where(AIModel.provider_id == provider.id)
        )
        await session.delete(provider)
        await log_action(
            session, user, settings, "provider_delete", "provider",
            str(provider_id), provider.name,
        )
        await session.commit()
        registry.clear_adapters()
        await callback.answer("Удалено", show_alert=True)
        await _show_list(callback, session, user, settings, 0)
        return

    await callback.answer("Неизвестное действие", show_alert=True)


async def _show_card(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    provider: Provider,
) -> None:
    configured = registry.is_configured(provider, settings)
    from app.core.logging import redact

    key_src = provider.api_key_env or "не задан"
    masked = "есть (скрыт)" if provider.api_key else "—"
    text = (
        f"🔑 <b>{provider.display_name}</b> (<code>{provider.name}</code>)\n\n"
        f"Тип: {provider.kind}\n"
        f"URL: <code>{provider.base_url}</code>\n"
        f"Ключ: {key_src} · в БД: {masked}\n"
        f"Настроено: {'да' if configured else 'нет'}\n"
        f"Статус: {provider.status}\n"
        f"Приоритет: {provider.priority}\n"
        f"Включено: {'да' if provider.enabled else 'нет'}\n"
        f"Проверка: "
        + (
            f"{provider.last_check_at:%d.%m %H:%M} UTC"
            if provider.last_check_at
            else "—"
        )
        + "\n"
    )
    if provider.last_error:
        text += f"Последняя ошибка: <code>{redact(provider.last_error)}</code>\n"
    await admin_edit(callback, text, provider_kb(provider.id, provider.enabled, provider.name == "polza"))


async def _show_provider_models(
    callback: CallbackQuery, session: "AsyncSession", provider: Provider,
    settings: Settings, page: int = 0,
) -> None:
    from html import escape
    from sqlalchemy import select
    from app.ai.model_sort import availability_rank, verified_working
    from app.ai.pricing import is_polza, model_credit_rate, PricingConfigurationError

    models = list((await session.execute(
        select(AIModel).where(AIModel.provider_id == provider.id).order_by(AIModel.priority, AIModel.id)
    )).scalars())
    ranked = []
    for model in models:
        usable = registry.model_usable(model, provider, settings)
        if usable and is_polza(provider):
            try:
                await model_credit_rate(session, model)
            except PricingConfigurationError:
                usable = False
        if model.status == "quota":
            usable = False
        ranked.append((model, usable))
    ranked.sort(key=lambda item: availability_rank(item[0], item[1]))
    pages = page_total(len(ranked), PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    lines = [f"🤖 Модели {escape(provider.display_name)} · {page + 1}/{pages}:",
             "🟢 проверена · ✅ настроена, но не проверена · ⚪ недоступна\n"]
    for model, usable in ranked[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
        mark = ("🟢" if verified_working(model) else "✅") if usable else "⚪"
        lines.append(f"{mark} <code>{escape(model.slug)}</code> — {escape(model.display_name)}")
    if not ranked:
        lines.append("Моделей нет. Добавьте через «➕ Добавить модель».")
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"a:api:{provider.id}:models_{page - 1}"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"a:api:{provider.id}:models_{page + 1}"))
    rows = [nav] if nav else []
    rows.extend([[InlineKeyboardButton(text="➕ Добавить модель", callback_data="a:m_add")],
                 [InlineKeyboardButton(text="⬅️ К подключению", callback_data=f"a:api:{provider.id}")]])
    await admin_edit(callback, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows))


@router.message(AdminStates.polza_key, F.text)
async def on_polza_key(message: Message, state: FSMContext, session: "AsyncSession", user: User, settings: Settings) -> None:
    if not has_permission(user, settings, Permission.MANAGE_KEYS):
        await state.clear()
        await message.answer("⛔ Нет прав")
        return
    if message.chat.type != "private":
        await state.clear()
        await message.answer("Не отправляйте ключ в группе. Отзовите его в Polza и используйте личный чат с ботом.")
        return
    key = (message.text or "").strip()
    try:
        await message.delete()
    except Exception:
        await message.answer("⚠️ Не удалось удалить сообщение с ключом. Удалите его вручную.")
    if not 8 <= len(key) <= 255 or any(c.isspace() for c in key):
        await message.answer("Некорректный формат ключа; попробуйте снова или /cancel.")
        return
    data = await state.get_data()
    provider = await session.get(Provider, data.get("polza_provider_id"))
    if provider is None or provider.name != "polza":
        await state.clear()
        await message.answer("Подключение не найдено.")
        return
    from app.ai.polza_catalog import CatalogError, fetch_catalog, sync_catalog, sync_summary, fetch_popularity, save_popularity, verify_key
    try:
        await verify_key(key)
        catalog = await fetch_catalog(key)
    except CatalogError:
        await message.answer("Не удалось проверить ключ или загрузить каталог. Ключ не сохранён; проверьте соединение и повторите.")
        return
    try:
        popularity = await fetch_popularity()
    except CatalogError:
        popularity = None
    # Официальный адрес обязателен: не отправляем ключ произвольному хосту.
    provider.base_url = "https://polza.ai/api/v1"
    provider.api_key = key
    provider.api_key_env = None
    provider.enabled = True
    provider.status = "unconfigured"
    added, updated, skipped = await sync_catalog(session, provider, catalog, user.telegram_id)
    if popularity is not None:
        await save_popularity(session, popularity, user.telegram_id)
    await log_action(session, user, settings, "polza_connect", "provider", str(provider.id), "каталог обновлён")
    await session.commit()
    await state.clear()
    registry.clear_adapters()
    popularity_note = ("Рейтинг популярности Polza обновлён." if popularity is not None
                       else "Рейтинг популярности пока не обновлён.")
    await message.answer("✅ Ключ проверен, Polza включена. " + sync_summary(added, updated, skipped)
                         + "\n" + popularity_note + " Цены проверяются перед каждым запросом.")


# ------------------------------------------------------------- FSM: подключение


@router.message(AdminStates.provider_name, F.text)
async def on_provider_name(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip().lower().replace(" ", "-")[:64]
    if not name.isidentifier() and not all(c.isalnum() or c in "-_" for c in name):
        await message.answer("Название: только буквы, цифры, дефис.")
        return
    await state.update_data(p_name=name)
    await state.set_state(AdminStates.provider_base_url)
    await message.answer(
        "Шаг 2/3 — базовый URL API (OpenAI-совместимый), например:\n"
        "<code>https://api.openai.com/v1</code>"
    )


@router.message(AdminStates.provider_base_url, F.text)
async def on_provider_url(message: Message, state: FSMContext) -> None:
    url = (message.text or "").strip()
    if not url.startswith(("http://", "https://")):
        await message.answer("URL должен начинаться с http:// или https://")
        return
    await state.update_data(p_url=url.rstrip("/"))
    await state.set_state(AdminStates.provider_key)
    await message.answer(
        "Шаг 3/3 — API-ключ.\n"
        "⚠️ Не отправляйте чужие ключи. Ключ хранится в БД и не "
        "отображается целиком.\n\n"
        "Отправьте ключ или нажмите «Пропустить» (для локальных серверов).",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="⏭ Пропустить", callback_data="a:api_key_skip")]
            ]
        ),
    )


@router.callback_query(AdminStates.provider_key, F.data == "a:api_key_skip")
async def on_provider_key_skip(
    callback: CallbackQuery, state: FSMContext
) -> None:
    await state.update_data(p_key="")
    await _create_provider(callback, state)


@router.message(AdminStates.provider_key, F.text)
async def on_provider_key(message: Message, state: FSMContext) -> None:
    key = (message.text or "").strip()
    if len(key) < 8:
        await message.answer("Ключ слишком короткий. Или нажмите «Пропустить».")
        return
    await state.update_data(p_key=key)

    class _CB:  # локальная заглушка для создания
        def __init__(self, m):
            self.message = m
            self.from_user = m.from_user
            self.bot = m.bot

        async def answer(self, *a, **k):  # noqa: ANN002, ANN003
            return None

    await _create_provider(_CB(message), state)


async def _create_provider(target, state: FSMContext) -> None:  # noqa: ANN001
    data = await state.get_data()
    await state.clear()
    from app.database.session import create_session

    session = create_session()
    try:
        from sqlalchemy import select
        from app.services.polza_only import POLICY_KEY
        from app.services.settings_service import get_raw

        if await get_raw(session, POLICY_KEY):
            await target.message.answer('Сейчас выбран режим только Polza; другие подключения не добавляются.')
            return
        existing = (
            await session.execute(select(Provider).where(Provider.name == data["p_name"]))
        ).scalar_one_or_none()
        if existing is not None:
            await target.message.answer("Подключение с таким именем уже есть.")
            return
        provider = Provider(
            name=data["p_name"],
            display_name=data["p_name"],
            kind="openai_compatible",
            base_url=data["p_url"],
            api_key=data.get("p_key") or None,
            api_key_env=None,
            enabled=True,
            priority=100,
            status="unconfigured",
        )
        session.add(provider)
        await session.commit()
        await target.message.answer(
            f"✅ Подключение «{provider.display_name}» создано.\n"
            "Добавьте модели кнопкой «➕ Добавить модель» и проверьте "
            "подключение «🧪 Проверить»."
        )
    finally:
        await session.close()


# ------------------------------------------------------------------ модели


@router.callback_query(F.data == "a:m_add")
async def cb_model_add(callback: CallbackQuery, state: FSMContext, user: User, settings: Settings, session: "AsyncSession") -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    await state.clear()
    await state.set_state(AdminStates.model_provider)
    await callback.answer()
    await _choose_model_provider(callback, session, 0)


async def _choose_model_provider(callback: CallbackQuery, session, page: int) -> None:
    from sqlalchemy import select
    providers = (await session.execute(select(Provider).where(Provider.enabled.is_(True)).order_by(Provider.priority, Provider.id))).scalars().all()
    if not providers:
        await callback.message.answer("Нет включённых подключений — сначала включите нужного провайдера.")
        return
    pages = max(1, (len(providers) + 7) // 8)
    page = max(0, min(page, pages - 1))
    rows = [[InlineKeyboardButton(text=p.display_name, callback_data=f"a:mp:{p.id}")] for p in providers[page * 8:(page + 1) * 8]]
    nav = []
    if page:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"a:mp_page:{page - 1}"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"a:mp_page:{page + 1}"))
    if nav:
        rows.append(nav)
    await callback.message.answer(f"➕ Модель: сначала выберите провайдера · {page + 1}/{pages}.",
                                  reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(AdminStates.model_provider, F.data.startswith("a:mp_page:"))
async def model_provider_page(callback: CallbackQuery, state: FSMContext, user: User, settings: Settings, session: "AsyncSession") -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    try:
        page = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer("Неверная страница", show_alert=True)
        return
    await callback.answer()
    await _choose_model_provider(callback, session, page)


@router.callback_query(AdminStates.model_provider, F.data.startswith("a:mp:"))
async def model_provider_pick(callback: CallbackQuery, state: FSMContext, user: User, settings: Settings, session: "AsyncSession") -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    try:
        provider_id = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer("Неверный провайдер", show_alert=True)
        return
    provider = await session.get(Provider, provider_id, populate_existing=True)
    if provider is None or not provider.enabled:
        await callback.answer("Провайдер недоступен", show_alert=True)
        return
    await state.update_data(m_provider_id=provider.id)
    await state.set_state(AdminStates.model_slug)
    await callback.answer("Провайдер выбран")
    await callback.message.answer("Шаг 1/4 — введите точный ID модели из каталога выбранного провайдера.")


@router.message(AdminStates.model_slug, F.text)
async def on_model_slug(message: Message, state: FSMContext) -> None:
    slug = (message.text or "").strip()[:120]
    if not slug or " " in slug:
        await message.answer("ID модели не должен содержать пробелы.")
        return
    await state.update_data(m_slug=slug)
    await state.set_state(AdminStates.model_display)
    await message.answer("Шаг 2/4 — отображаемое имя (например «GPT-6 Luna»):")


@router.message(AdminStates.model_display, F.text)
async def on_model_display(message: Message, state: FSMContext, session: "AsyncSession") -> None:
    display = (message.text or "").strip()[:120]
    if not display:
        await message.answer("Имя не может быть пустым.")
        return
    await state.update_data(m_display=display)
    await state.set_state(AdminStates.model_price_in)
    data = await state.get_data()
    provider = await session.get(Provider, data.get("m_provider_id")) if data.get("m_provider_id") else None
    from app.ai.pricing import is_polza
    if provider and is_polza(provider):
        await message.answer("Шаг 3/4 — актуальная цена Polza за 1 млн входных токенов в РУБЛЯХ. Сверьте каталог провайдера; число больше нуля.")
    else:
        await message.answer("Шаг 3/4 — цена входящих токенов за 1М в USD (0 — цена не задана):")


@router.message(AdminStates.model_price_in, F.text)
async def on_model_price_in(message: Message, state: FSMContext, session: "AsyncSession") -> None:
    try:
        price = Decimal((message.text or "0").strip().replace(",", "."))
        if not price.is_finite() or not Decimal("0") <= price <= Decimal("1000000"):
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        await message.answer("Укажите число, например 0.15 или 0.")
        return
    data = await state.get_data()
    provider = await session.get(Provider, data.get("m_provider_id")) if data.get("m_provider_id") else None
    from app.ai.pricing import is_polza
    if provider and is_polza(provider) and price < Decimal("0.001"):
        await message.answer("Для Polza укажите подтверждённую цену больше нуля (от 0.001 ₽).")
        return
    await state.update_data(m_price_in=str(price))
    await state.set_state(AdminStates.model_price_out)
    await message.answer("Шаг 4/4 — цена исходящих токенов за 1М в " + ("РУБЛЯХ:" if provider and is_polza(provider) else "USD:"))


@router.message(AdminStates.model_price_out, F.text)
async def on_model_price_out(
    message: Message, state: FSMContext, session: "AsyncSession", user: User, settings: Settings
) -> None:
    if not has_permission(user, settings, Permission.MANAGE_KEYS):
        await state.clear()
        await message.answer("⛔ Нет прав")
        return
    try:
        price = Decimal((message.text or "0").strip().replace(",", "."))
        if not price.is_finite() or not Decimal("0") <= price <= Decimal("1000000"):
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        await message.answer("Укажите число от 0 до 1000000.")
        return
    data = await state.get_data()
    from sqlalchemy import select
    provider = await session.get(Provider, data.get("m_provider_id")) if data.get("m_provider_id") else None
    if provider is None or not provider.enabled:
        await state.clear()
        await message.answer("Провайдер не выбран или отключён. Начните добавление модели заново.")
        return

    from app.ai.pricing import is_polza
    polza = is_polza(provider)
    if polza and price < Decimal("0.001"):
        await message.answer("Для Polza укажите подтверждённую цену больше нуля (от 0.001 ₽).")
        return
    existing = (
        await session.execute(select(AIModel).where(AIModel.slug == data["m_slug"]))
    ).scalar_one_or_none()
    if existing is not None:
        await message.answer("Модель с таким ID уже есть в реестре.")
        return

    model = AIModel(
        provider_id=provider.id,
        slug=data["m_slug"],
        display_name=data["m_display"],
        description="Добавлено администратором",
        category="text",
        capabilities="text",
        is_free=False,
        allowed_plans="trial,premium,pro",
        price_in=Decimal("0") if polza else Decimal(data["m_price_in"]),
        price_out=Decimal("0") if polza else Decimal(price),
        enabled=True,
        status=ModelStatus.UNCONFIGURED.value,
        priority=100,
    )
    session.add(model)
    await session.flush()
    if polza:
        from app.services.settings_service import set_value
        await set_value(session, f"polza_rub_in:{model.id}", data["m_price_in"], updated_by=user.telegram_id)
        await set_value(session, f"polza_rub_out:{model.id}", str(price), updated_by=user.telegram_id)
    await log_action(
        session, user, settings, "model_add", "model", model.slug,
        f"provider={provider.name}",
    )
    await session.commit()
    await state.clear()
    note = " Цены Polza сохранены вручную: следите за их актуальностью." if polza else ""
    await message.answer(
        f"✅ Модель <code>{model.slug}</code> добавлена "
        f"(провайдер: {provider.display_name}).\n"
        "Не забудьте проверить подключение провайдера." + note
    )


async def _get_model(session, model_id: int) -> Optional[AIModel]:  # noqa: ANN001
    return await session.get(AIModel, model_id)


@router.callback_query(F.data.startswith("a:models"))
async def cb_models_list(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    parts = callback.data.split(":")
    page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0

    from sqlalchemy import select

    models = list(
        (await session.execute(select(AIModel).order_by(AIModel.priority, AIModel.display_name))).scalars()
    )
    from app.ai.pricing import is_polza
    models = [model for model in models if (provider := await session.get(Provider, model.provider_id)) and is_polza(provider)]
    from app.ai.model_sort import SORT_LABELS, sort_entries, availability_rank, verified_working
    from app.ai.pricing import is_polza, model_credit_rate, PricingConfigurationError
    order = parts[3] if len(parts) > 3 and parts[3] in SORT_LABELS else "default"
    ordered = await sort_entries(session, [(model,) for model in models], settings, order)
    ranked = []
    for (model,) in ordered:
        provider = await session.get(Provider, model.provider_id)
        usable = bool(provider and registry.model_usable(model, provider, settings))
        if usable and is_polza(provider):
            try:
                await model_credit_rate(session, model)
            except PricingConfigurationError:
                usable = False
        if model.status == "quota":
            usable = False
        ranked.append((model, usable))
    ranked.sort(key=lambda entry: availability_rank(entry[0], entry[1]))
    models = [model for model, _ in ranked]
    marks = {model.id: ("ok" if usable and verified_working(model) else "unconfigured" if not usable else "configured") for model, usable in ranked}
    total = len(models)
    total_pages = page_total(total, PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = models[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    rows = [(m.id, m.display_name, marks[m.id]) for m in chunk]
    text = (
        "🤖 <b>Управление нейросетями</b>\n\n"
        "🟢 проверена · ✅ настроена, но не проверена · ⚪ недоступна\n"
        f"Всего: {total} · Страница {page + 1}/{total_pages}\n"
        f"Сортировка: {SORT_LABELS[order]}. Мощность: достоверный рейтинг отсутствует."
    )
    await admin_edit(callback, text, models_admin_kb(rows, page, total_pages, order))


@router.callback_query(F.data.startswith("a:m:"))
async def cb_model_actions(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    parts = callback.data.split(":")
    try:
        model_id = int(parts[2])
    except (IndexError, ValueError):
        return
    action = parts[3] if len(parts) > 3 else None
    model = await _get_model(session, model_id)
    if model is None:
        await callback.answer("Модель не найдена", show_alert=True)
        return
    provider = await session.get(Provider, model.provider_id)
    from app.services.polza_only import POLICY_KEY
    from app.services.settings_service import get_raw
    if provider is None or (provider.name != 'polza' and await get_raw(session, POLICY_KEY)):
        await callback.answer('Старая модель скрыта: используется только Polza.', show_alert=True)
        return

    if action is None:
        await _show_model_card(callback, session, user, settings, model, provider)
        return

    if action == "nc_rate":
        await state.set_state(AdminStates.model_nc_rate)
        await state.update_data(nc_model_id=model.id)
        await callback.answer()
        from app.ai.pricing import is_polza
        if provider and is_polza(provider):
            await callback.message.answer(
                "Введите ДВЕ актуальные цены Polza в рублях за 1 млн токенов: вход выход, например 5.49 10.99. "
                "Проверьте цены в каталоге Polza и вводите вручную. Текстовые NC будут рассчитаны из 1,66 ₽/⭐ и 20% маржи; "
                "фото и дополнительные сборы не включены. /cancel — отмена."
            )
        else:
            await callback.message.answer(
                "🪙 Введите цену NC за 1000 входных и выходных токенов (например, 10). "
                "Число больше 0; /cancel — отмена. Себестоимость API не изменится."
            )
        return

    if action == "toggle":
        model.enabled = not model.enabled
        await log_action(
            session, user, settings, "model_toggle", "model", model.slug,
            f"enabled={model.enabled}",
        )
        await session.commit()
        await callback.answer(
            "Включена" if model.enabled else "Отключена", show_alert=True
        )
        await _show_model_card(callback, session, user, settings, model, provider)
        return

    if action == "default":
        # Снимаем is_default у остальных
        from sqlalchemy import select

        others = (
            (await session.execute(select(AIModel).where(AIModel.is_default.is_(True))))
            .scalars()
            .all()
        )
        for o in others:
            o.is_default = False
        model.is_default = True
        await log_action(
            session, user, settings, "model_default", "model", model.slug, None
        )
        await session.commit()
        await callback.answer("Модель по умолчанию изменена", show_alert=True)
        await _show_model_card(callback, session, user, settings, model, provider)
        return

    if action == "paid_only":
        model.allowed_plans = "trial,premium,pro"
        model.is_free = False
        await session.commit()
        await callback.answer("Доступ: только платные тарифы", show_alert=True)
        await _show_model_card(callback, session, user, settings, model, provider)
        return

    if action == "allow_free":
        model.is_free = True
        model.allowed_plans = ""
        await session.commit()
        await callback.answer("Модель разрешена для FREE", show_alert=True)
        await _show_model_card(callback, session, user, settings, model, provider)
        return

    if action == "test":
        await callback.answer("Используйте платную проверку моделей в панели: она учитывает списание NC.", show_alert=True)
        return

    if action == "del":
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="⚠️ Да, удалить", callback_data=f"a:m:{model.id}:del_yes"
                    ),
                    InlineKeyboardButton(text="Отмена", callback_data="a:models:0"),
                ]
            ]
        )
        await callback.message.answer(
            f"Удалить модель «{model.display_name}» ({model.slug})?",
            reply_markup=kb,
        )
        await callback.answer()
        return

    if action == "del_yes":
        slug = model.slug
        await session.delete(model)
        await log_action(
            session, user, settings, "model_delete", "model", slug, None
        )
        await session.commit()
        await callback.answer("Удалено", show_alert=True)
        await cb_models_list(callback, session, user, settings)
        return

    await callback.answer("Неизвестное действие", show_alert=True)


async def _show_model_card(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    model: AIModel,
    provider: Optional[Provider],
) -> None:
    from app.ai.capabilities import describe
    from app.ai.pricing import (model_credit_rate, PolzaRate, PricingConfigurationError,
                                polza_rates_per_thousand, is_polza)
    try:
        nc_rate = await model_credit_rate(session, model)
    except PricingConfigurationError:
        nc_rate = None
        rate_text = "не настроен: запросы отключены"
    else:
        if isinstance(nc_rate, PolzaRate):
            rate_in, rate_out = polza_rates_per_thousand(nc_rate)
            rate_text = f"{rate_in:.3f} / {rate_out:.3f} NC за 1000 входных / выходных"
        else:
            rate_text = f"{nc_rate} NC / 1000 токенов" if nc_rate is not None else "по цене API и курсу USD→NC"
    if provider and is_polza(provider):
        api_price = (f"{nc_rate.input_rub_per_million} / {nc_rate.output_rub_per_million} ₽ за 1М токенов (введено владельцем)"
                     if isinstance(nc_rate, PolzaRate) else "не настроена в ₽")
        api_price += " · USD-статистика Polza не учитывает эти расходы"
    else:
        api_price = f"{model.price_in} / {model.price_out} $ за 1М токенов"

    text = (
        f"🤖 <b>{model.display_name}</b>\n\n"
        f"ID: <code>{model.slug}</code>\n"
        f"Провайдер: {provider.display_name if provider else '—'}\n"
        f"Категория: {model.category} · Возможности: {describe(model)}\n"
        f"FREE: {'да' if model.is_free else 'нет'}\n"
        f"Тарифы: {model.allowed_plans or 'все'}\n"
        f"Цена API: {api_price}\n"
        f"Цена пользователю: {rate_text}\n"
        f"Статус: {model.status} · Включена: {'да' if model.enabled else 'нет'}\n"
        f"По умолчанию: {'да' if model.is_default else 'нет'}\n"
        f"Запросов: {model.requests_total} · Ошибок: {model.errors_total}\n"
        f"Ср. ответ: "
        + (f"{model.avg_latency_ms:.0f} мс" if model.avg_latency_ms else "—")
        + "\n"
    )
    if model.last_error:
        from app.core.logging import redact

        text += f"Ошибка: <code>{redact(model.last_error)}</code>\n"
    await admin_edit(
        callback, text, model_kb(model.id, model.enabled, model.is_default)
    )


async def _test_model(
    session, settings: Settings, model: AIModel, provider: Optional[Provider]  # noqa: ANN001
) -> str:
    """Реальный минимальный запрос к модели (max_tokens=8)."""
    if provider is None:
        return "❌ Провайдер не найден."
    if not registry.is_configured(provider, settings):
        return "❌ Ключ провайдера не настроен."
    from app.ai.providers.base import ChatMessage

    adapter = registry.get_adapter(provider, settings)
    try:
        result = await adapter.chat(
            model.slug,
            [ChatMessage(role="user", content="ping")],
            max_tokens=8,
            timeout=20.0,
        )
    except Exception as exc:  # noqa: BLE001
        from app.core.logging import redact

        model.status = ModelStatus.DOWN.value
        model.last_error = str(exc)[:200]
        model.last_checked_at = datetime.utcnow()
        await session.commit()
        return f"❌ Модель не ответила: {redact(str(exc))[:300]}"

    model.status = ModelStatus.OK.value
    model.last_error = None
    model.last_checked_at = datetime.utcnow()
    await session.commit()
    return (
        f"✅ Модель работает: ответ получен за {result.latency_ms:.0f} мс "
        f"(токены {result.usage.tokens_in}/{result.usage.tokens_out})."
    )


@router.message(AdminStates.model_nc_rate, F.text)
async def on_model_nc_rate(message: Message, session: "AsyncSession", user: User,
                           settings: Settings, state: FSMContext) -> None:
    from app.services.settings_service import set_value
    if not has_permission(user, settings, Permission.MANAGE_KEYS):
        await state.clear()
        await message.answer("⛔ Нет прав")
        return
    data = await state.get_data()
    model = await session.get(AIModel, data.get("nc_model_id"))
    if model is None:
        await state.clear()
        await message.answer("Модель не найдена.")
        return
    provider = await session.get(Provider, model.provider_id)
    from app.ai.pricing import is_polza, PolzaRate, polza_rates_per_thousand
    raw = (message.text or "").strip().replace(",", ".").split()
    if provider and is_polza(provider):
        try:
            if len(raw) != 2:
                raise ValueError
            rub_in, rub_out = map(Decimal, raw)
            if any(not value.is_finite() or not Decimal("0.001") <= value <= Decimal("1000000") for value in (rub_in, rub_out)):
                raise ValueError
        except (ValueError, InvalidOperation):
            await message.answer("Введите две цены в ₽ за 1 млн токенов через пробел, каждая от 0.001 до 1000000.")
            return
        await set_value(session, f"polza_rub_in:{model.id}", str(rub_in), updated_by=user.telegram_id)
        await set_value(session, f"polza_rub_out:{model.id}", str(rub_out), updated_by=user.telegram_id)
        await log_action(session, user, settings, "polza_rate", "model", model.slug, f"in={rub_in},out={rub_out}")
        await session.commit()
        await state.clear()
        rate_in, rate_out = polza_rates_per_thousand(PolzaRate(rub_in, rub_out))
        await message.answer(f"✅ Текстовая цена: {rate_in:.3f} / {rate_out:.3f} NC за 1000 входных / выходных. "
                             "Проверяйте цены Polza: они не обновляются автоматически.")
        return
    try:
        if len(raw) != 1:
            raise ValueError
        value = Decimal(raw[0])
        if not value.is_finite() or not Decimal("0.001") <= value <= Decimal("1000000"):
            raise ValueError
    except (ValueError, InvalidOperation):
        await message.answer("Введите число от 0.001 до 1000000 NC за 1000 токенов.")
        return
    await set_value(session, f"model_nc_rate:{model.id}", value, updated_by=user.telegram_id)
    await log_action(session, user, settings, "model_nc_rate", "model", model.slug, str(value))
    await session.commit()
    await state.clear()
    await message.answer(f"✅ Стоимость: {value} NC за 1000 входных и выходных токенов.")
