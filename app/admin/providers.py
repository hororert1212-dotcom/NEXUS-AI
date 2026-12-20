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


@router.callback_query(F.data.startswith("a:api"))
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
        provider_id = int(parts[1])
    except (IndexError, ValueError):
        await _show_list(callback, session, user, settings, 0)
        return
    action = parts[2] if len(parts) > 2 else None
    arg = parts[3] if len(parts) > 3 else None

    provider = await session.get(Provider, provider_id)
    if provider is None and action != "test":
        await callback.answer("Подключение не найдено", show_alert=True)
        return

    if action is None:
        await _show_card(callback, session, user, settings, provider)
        return

    if action == "toggle":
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

    if action == "models":
        await _show_provider_models(callback, session, provider)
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
    await admin_edit(callback, text, provider_kb(provider.id, provider.enabled))


async def _show_provider_models(
    callback: CallbackQuery, session: "AsyncSession", provider: Provider
) -> None:
    from sqlalchemy import select

    models = list(
        (
            await session.execute(
                select(AIModel)
                .where(AIModel.provider_id == provider.id)
                .order_by(AIModel.priority)
            )
        ).scalars()
    )
    lines = [f"🤖 Модели {provider.display_name}:\n"]
    for m in models:
        mark = "🟢" if m.enabled else "⏸"
        lines.append(
            f"{mark} <code>{m.slug}</code> — {m.display_name} "
            f"({m.status}, free={m.is_free})"
        )
    if not models:
        lines.append("Моделей нет. Добавьте через «➕ Добавить модель».")
    await admin_edit(
        callback,
        "\n".join(lines),
        InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="➕ Добавить модель",
                        callback_data="a:m_add",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="⬅️ К подключению",
                        callback_data=f"a:api:{provider.id}",
                    )
                ],
            ]
        ),
    )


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
async def cb_model_add(callback: CallbackQuery, state: FSMContext, user: User, settings: Settings) -> None:
    if await ensure_admin(callback, user, settings, Permission.MANAGE_KEYS) is None:
        return
    await state.clear()
    await state.set_state(AdminStates.model_slug)
    await callback.answer()
    await callback.message.answer(
        "➕ <b>Новая модель</b>\n\n"
        "Шаг 1/4 — реальный ID модели у провайдера (точно как в API), "
        "например <code>gpt-6-luna</code> или <code>deepseek-v4-flash</code>."
    )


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
async def on_model_display(message: Message, state: FSMContext) -> None:
    display = (message.text or "").strip()[:120]
    if not display:
        await message.answer("Имя не может быть пустым.")
        return
    await state.update_data(m_display=display)
    await state.set_state(AdminStates.model_price_in)
    await message.answer(
        "Шаг 3/4 — цена входящих токенов за 1М в USD "
        "(0 — не тарифицировать):"
    )


@router.message(AdminStates.model_price_in, F.text)
async def on_model_price_in(message: Message, state: FSMContext) -> None:
    try:
        price = Decimal((message.text or "0").strip().replace(",", "."))
        if price < 0:
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        await message.answer("Укажите число, например 0.15 или 0.")
        return
    await state.update_data(m_price_in=str(price))
    await state.set_state(AdminStates.model_price_out)
    await message.answer("Шаг 4/4 — цена исходящих токенов за 1М в USD:")


@router.message(AdminStates.model_price_out, F.text)
async def on_model_price_out(
    message: Message, state: FSMContext, session: "AsyncSession", user: User, settings: Settings
) -> None:
    try:
        price = Decimal((message.text or "0").strip().replace(",", "."))
        if price < 0:
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        await message.answer("Укажите число, например 0.6 или 0.")
        return
    data = await state.get_data()
    await state.clear()

    from sqlalchemy import select

    providers = list(
        (await session.execute(select(Provider).order_by(Provider.priority))).scalars()
    )
    enabled_providers = [p for p in providers if p.enabled]
    if not enabled_providers:
        await message.answer("Нет включённых подключений — сначала создайте его.")
        return
    provider = enabled_providers[0]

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
        price_in=Decimal(data["m_price_in"]),
        price_out=Decimal(price),
        enabled=True,
        status=ModelStatus.UNCONFIGURED.value,
        priority=100,
    )
    session.add(model)
    await log_action(
        session, user, settings, "model_add", "model", model.slug,
        f"provider={provider.name}",
    )
    await session.commit()
    await message.answer(
        f"✅ Модель <code>{model.slug}</code> добавлена "
        f"(провайдер: {provider.display_name}).\n"
        "Не забудьте проверить подключение провайдера."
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
        (await session.execute(select(AIModel).order_by(AIModel.priority))).scalars()
    )
    total = len(models)
    total_pages = page_total(total, PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = models[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    rows = [(m.id, m.display_name, m.status) for m in chunk]
    text = (
        "🤖 <b>Управление нейросетями</b>\n\n"
        "🟢 работает · 🔴 недоступна · 🟠 квота · ⚪ не настроена\n"
        f"Всего: {total} · Страница {page + 1}/{total_pages}"
    )
    await admin_edit(callback, text, models_admin_kb(rows, page, total_pages))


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

    if action is None:
        await _show_model_card(callback, session, user, settings, model, provider)
        return

    if action == "nc_rate":
        await state.set_state(AdminStates.model_nc_rate)
        await state.update_data(nc_model_id=model.id)
        await callback.answer()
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
        await callback.answer("Тестирую запрос…")
        result = await _test_model(session, settings, model, provider)
        await callback.message.answer(result)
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
    from app.ai.pricing import model_credit_rate
    nc_rate = await model_credit_rate(session, model)
    rate_text = f"{nc_rate} NC / 1000 токенов" if nc_rate is not None else "по цене API и курсу USD→NC"

    text = (
        f"🤖 <b>{model.display_name}</b>\n\n"
        f"ID: <code>{model.slug}</code>\n"
        f"Провайдер: {provider.display_name if provider else '—'}\n"
        f"Категория: {model.category} · Возможности: {describe(model)}\n"
        f"FREE: {'да' if model.is_free else 'нет'}\n"
        f"Тарифы: {model.allowed_plans or 'все'}\n"
        f"Цена API: {model.price_in} / {model.price_out} $ за 1М токенов\n"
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
    try:
        value = Decimal((message.text or "").strip().replace(",", "."))
        if not value.is_finite() or not Decimal("0.001") <= value <= Decimal("1000000"):
            raise ValueError
    except (ValueError, InvalidOperation):
        await message.answer("Введите число от 0.001 до 1000000 NC за 1000 токенов.")
        return
    data = await state.get_data()
    model = await session.get(AIModel, data.get("nc_model_id"))
    if model is None:
        await state.clear()
        await message.answer("Модель не найдена.")
        return
    await set_value(session, f"model_nc_rate:{model.id}", value, updated_by=user.telegram_id)
    await log_action(session, user, settings, "model_nc_rate", "model", model.slug, str(value))
    await session.commit()
    await state.clear()
    await message.answer(f"✅ Стоимость: {value} NC за 1000 входных и выходных токенов.")
