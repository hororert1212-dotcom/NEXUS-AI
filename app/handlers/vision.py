"""Анализ фотографий: подпись, меню действий, вопросы к изображению."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Optional

from aiogram import F, Router
from aiogram.filters.state import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.config import Settings
from app.database.models import User
from app.keyboards.user import photo_actions_kb
from app.services import chat_service
from app.states import PhotoAskStates
from app.utils.files import FileTooLarge, image_to_base64
from app.utils.text import split_message
from app.services.message_cleanup import preserve_ai_response
from app.services.interface_language import language as interface_language
from app.services.display_currency import format_charge
from app.utils.request_progress import run_with_progress

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="vision")

TTL_S = 600  # фото хранится в памяти 10 минут
_pending: dict[int, dict] = {}

ACTION_PROMPTS: dict[str, str] = {
    "analyze": (
        "Проанализируй изображение подробно: что на нём изображено, "
        "ключевые детали, контекст и возможное назначение."
    ),
    "ocr": (
        "Извлеки и полностью распознай весь текст на изображении. "
        "Сохрани структуру (абзацы, списки). Если текста нет — так и напиши."
    ),
    "translate": (
        "Переведи весь текст, видимый на изображении, на русский язык. "
        "Если текст уже на русском — переведи на английский. "
        "Сначала приведи оригинал, затем перевод."
    ),
    "explain": (
        "Объясни содержание изображения простыми словами: "
        "что происходит, какие элементы важны, какой вывод можно сделать."
    ),
    "prompt": (
        "Составь детальный промпт для генерации изображения по этому фото: "
        "опиши сцену, стиль, освещение, композицию и детали. "
        "Промпт — на английском языке."
    ),
}

PLANNED_ACTIONS = {
    "edit": "✏️ Редактирование фото",
    "animate": "🎬 Оживление фотографии",
    "to3d": "🧊 Превращение в 3D",
}


def _store(user_id: int, payload: dict) -> None:
    payload["ts"] = time.time()
    _pending[user_id] = payload


def _get(user_id: int) -> Optional[dict]:
    item = _pending.get(user_id)
    if item is None:
        return None
    if time.time() - item.get("ts", 0) > TTL_S:
        _pending.pop(user_id, None)
        return None
    return item


async def _run_vision(
    target: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    prompt: str,
) -> None:
    item = _get(user.telegram_id)
    if item is None:
        await target.answer(
            "📷 Фото не найдено (устарело). Отправьте изображение заново."
        )
        return
    try:
        await target.chat.typing()
    except Exception:  # noqa: BLE001
        pass
    outcome = await run_with_progress(
        target,
        lambda on_reserved: chat_service.handle_vision(
            session, user, settings, image_b64=item["b64"], mime=item["mime"],
            prompt=prompt, on_reserved=on_reserved,
        ),
        format_charge=lambda amount: format_charge(session, user.telegram_id, amount),
        lang=await interface_language(session, user.telegram_id),
    )
    if not outcome.ok:
        await target.answer(outcome.user_error or "Ошибка анализа.")
        return
    for part in split_message(outcome.text):
        with preserve_ai_response():
            await target.answer(part)
    footer = f"🤖 {outcome.model.display_name if outcome.model else '—'}"
    if outcome.credits_spent > 0:
        footer += f" · {await format_charge(session, user.telegram_id, outcome.credits_spent)}"
    if outcome.warnings:
        footer += "\nℹ️ " + "; ".join(outcome.warnings)
    await target.answer(footer, reply_markup=photo_actions_kb())


@router.message(StateFilter(None), F.photo)
async def on_photo(
    message: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    """Фото: с подписью — сразу анализ; без подписи — меню действий."""
    photo = message.photo[-1] if message.photo else None
    if photo is None:
        return
    if photo.file_size and photo.file_size > settings.max_photo_mb * 1024 * 1024:
        await message.answer(
            f"🚫 Фото слишком большое (максимум {settings.max_photo_mb} МБ)."
        )
        return
    try:
        b64, mime = await image_to_base64(message.bot, photo.file_id, settings)
    except FileTooLarge as exc:
        await message.answer(f"🚫 {exc}")
        return
    except Exception:  # noqa: BLE001
        logger.exception("Ошибка скачивания фото")
        await message.answer("❌ Не удалось скачать фото. Попробуйте ещё раз.")
        return

    _store(user.telegram_id, {"b64": b64, "mime": mime, "file_id": photo.file_id})

    caption = (message.caption or "").strip()
    if caption:
        await _run_vision(message, session, user, settings, caption)
        return

    await message.answer(
        "📷 <b>Что сделать с фотографией?</b>",
        reply_markup=photo_actions_kb(),
    )


@router.callback_query(F.data.in_({f"v:{a}" for a in ACTION_PROMPTS}))
async def cb_action(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    action = callback.data.split(":", 1)[1]
    if _get(user.telegram_id) is None:
        await callback.answer(
            "Фото не найдено — отправьте изображение заново", show_alert=True
        )
        return
    await callback.answer()
    await _run_vision(callback.message, session, user, settings, ACTION_PROMPTS[action])


@router.callback_query(F.data.in_({f"v:{a}" for a in PLANNED_ACTIONS}))
async def cb_planned(callback: CallbackQuery) -> None:
    action = callback.data.split(":", 1)[1]
    label = PLANNED_ACTIONS.get(action, "Функция")
    await callback.answer(f"{label}: в разработке", show_alert=True)
    await callback.message.answer(
        f"🟠 {label} — раздел ещё в разработке.\n"
        "Следите за обновлениями в ROADMAP.md проекта."
    )


@router.callback_query(F.data == "v:ask")
async def cb_ask_start(callback: CallbackQuery, state: FSMContext) -> None:
    if _get(callback.from_user.id) is None:
        await callback.answer(
            "Фото не найдено — отправьте изображение заново", show_alert=True
        )
        return
    await state.set_state(PhotoAskStates.waiting)
    await callback.answer()
    await callback.message.answer("💬 Задайте вопрос по фотографии одним сообщением:")


@router.message(PhotoAskStates.waiting, F.text)
async def on_photo_question(
    message: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    await state.clear()
    await _run_vision(message, session, user, settings, message.text or "")
