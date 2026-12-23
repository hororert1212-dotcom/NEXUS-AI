"""Анализ документов: PDF, TXT, DOCX, CSV, XLSX, JSON, исходный код."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from html import escape
from typing import TYPE_CHECKING, Optional

from aiogram import F, Router
from aiogram.filters.state import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.config import Settings
from app.database.models import User
from app.keyboards.user import doc_actions_kb
from app.services import chat_service
from app.states import DocAskStates
from app.utils import files as files_utils
from app.utils.text import split_message
from app.services.message_cleanup import preserve_ai_response
from app.services.interface_language import language as interface_language
from app.services.display_currency import format_charge
from app.utils.request_progress import run_with_progress

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
router = Router(name="documents")

TTL_S = 900  # документ хранится в памяти 15 минут
_pending: dict[tuple[int, int], dict] = {}
MAX_PENDING = 256

DOC_ACTION_PROMPTS: dict[str, str] = {
    "summary": "Сделай краткое содержание документа (5–10 ключевых пунктов).",
    "translate": (
        "Переведи содержание документа на русский язык. "
        "Если документ уже на русском — переведи на английский. "
        "Сохрани структуру."
    ),
    "extract": (
        "Извлеки основной текст документа в чистом виде, "
        "без комментариев, сохранив структуру."
    ),
}
# «Поиск информации» (doc:search) обрабатывается отдельно через FSM —
# пользователь вводит поисковый запрос.


def _store(user_id: int, chat_id: int, payload: dict) -> None:
    """Изоляция личного документа от других чатов и ограниченный срок хранения."""
    key = (chat_id, user_id)
    payload["ts"] = time.monotonic()
    if key not in _pending and len(_pending) >= MAX_PENDING:
        oldest = min(_pending, key=lambda item: _pending[item]["ts"])
        _pending.pop(oldest, None)
    _pending[key] = payload
    stamp = payload["ts"]
    def expire():
        current = _pending.get(key)
        if current is not None and current.get("ts") == stamp:
            _pending.pop(key, None)
    asyncio.get_running_loop().call_later(TTL_S, expire)


def _get(user_id: int, chat_id: int) -> Optional[dict]:
    key = (chat_id, user_id)
    item = _pending.get(key)
    if item is None:
        return None
    if time.monotonic() - item.get("ts", 0) > TTL_S:
        _pending.pop(key, None)
        return None
    return item


async def _run_doc_action(
    target: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    prompt: str,
    category: str = "docs",
) -> None:
    item = _get(user.telegram_id, target.chat.id)
    if item is None:
        await target.answer(
            "📄 Документ не найден (устарел). Отправьте файл заново."
        )
        return
    context = (
        f"Вот содержимое файла «{item['name']}»:\n\n"
        f"---\n{item['text']}\n---\n\n{prompt}"
    )
    try:
        await target.chat.typing()
    except Exception:  # noqa: BLE001
        pass
    outcome = await run_with_progress(
        target,
        lambda on_reserved: chat_service.handle_text(
            session, user, settings, context, kind="doc", category=category,
            max_user_text=len(context), on_reserved=on_reserved,
        ),
        format_charge=lambda amount: format_charge(session, user.telegram_id, amount),
        lang=await interface_language(session, user.telegram_id),
    )
    if not outcome.ok:
        await target.answer(outcome.user_error or "Ошибка обработки документа.")
        return
    for part in split_message(outcome.text):
        with preserve_ai_response():
            await target.answer(part)
    footer = f"🤖 {outcome.model.display_name if outcome.model else '—'}"
    if outcome.credits_spent > 0:
        footer += f" · {await format_charge(session, user.telegram_id, outcome.credits_spent)}"
    await target.answer(footer, reply_markup=doc_actions_kb())


@router.message(StateFilter(None), F.document)
async def on_document(
    message: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    document = message.document
    if document is None:
        return
    if document.file_size and document.file_size > settings.max_doc_mb * 1024 * 1024:
        await message.answer(
            f"🚫 Файл слишком большой (максимум {settings.max_doc_mb} МБ)."
        )
        return

    filename = document.file_name or "document"
    ext = os.path.splitext(filename)[1].lower()
    supported = files_utils.TEXT_EXTENSIONS | files_utils.DOC_EXTENSIONS
    if ext and ext not in supported:
        await message.answer(
            f"🚫 Формат {escape(ext)} не поддерживается.\n"
            "Доступны: PDF, TXT, DOCX, CSV, XLSX, JSON, исходный код."
        )
        return

    path: Optional[str] = None
    try:
        path = await files_utils.download_to_temp(
            message.bot, document.file_id, filename, settings
        )
        raw_text = files_utils.extract_text(path, filename, settings.max_doc_chars)
        text = files_utils.validate_extracted(raw_text, settings)
        if not text.strip():
            await message.answer("📄 Не удалось извлечь текст из файла.")
            return
    except files_utils.FileTooLarge as exc:
        await message.answer(f"🚫 {exc}")
        return
    except files_utils.UnsupportedFormat as exc:
        await message.answer(f"🚫 {exc}")
        return
    except Exception:  # noqa: BLE001
        logger.exception("Ошибка обработки документа")
        await message.answer("❌ Не удалось обработать файл.")
        return
    finally:
        files_utils.cleanup(path)

    _store(user.telegram_id, message.chat.id, {"name": filename, "text": text})

    caption = (message.caption or "").strip()
    if caption:
        context = (
            f"Вот содержимое файла «{filename}»:\n\n---\n{text}\n---\n\n{caption}"
        )
        outcome = await run_with_progress(
            message,
            lambda on_reserved: chat_service.handle_text(
                session, user, settings, context, kind="doc", category="docs",
                max_user_text=len(context), on_reserved=on_reserved,
            ),
            format_charge=lambda amount: format_charge(session, user.telegram_id, amount),
            lang=await interface_language(session, user.telegram_id),
        )
        if not outcome.ok:
            await message.answer(outcome.user_error or "Ошибка.")
            return
        for part in split_message(outcome.text):
            with preserve_ai_response():
                await message.answer(part)
        await message.answer(
            f"🤖 {outcome.model.display_name if outcome.model else '—'} · {await format_charge(session, user.telegram_id, outcome.credits_spent)}",
            reply_markup=doc_actions_kb(),
        )
        return

    preview = text[:200].replace("\n", " ")
    await message.answer(
        f"📄 <b>{escape(filename)}</b>\n"
        f"Размер текста: {len(text):,} симв.\n"
        f"Превью: {escape(preview)}…\n\n"
        "Что сделать с документом?",
        reply_markup=doc_actions_kb(),
    )


@router.callback_query(F.data.in_({f"doc:{a}" for a in DOC_ACTION_PROMPTS}))
async def cb_doc_action(
    callback: CallbackQuery,
    session: "AsyncSession",
    user: User,
    settings: Settings,
) -> None:
    action = callback.data.split(":", 1)[1]
    if _get(user.telegram_id, callback.message.chat.id) is None:
        await callback.answer(
            "Документ не найден — отправьте файл заново", show_alert=True
        )
        return
    await callback.answer()
    await _run_doc_action(
        callback.message, session, user, settings, DOC_ACTION_PROMPTS[action]
    )


@router.callback_query(F.data == "doc:ask")
async def cb_doc_ask(callback: CallbackQuery, state: FSMContext) -> None:
    if _get(callback.from_user.id, callback.message.chat.id) is None:
        await callback.answer(
            "Документ не найден — отправьте файл заново", show_alert=True
        )
        return
    await state.set_state(DocAskStates.waiting)
    await callback.answer()
    await callback.message.answer(
        "❓ Задайте вопрос по документу одним сообщением:"
    )


@router.callback_query(F.data == "doc:search")
async def cb_doc_search(callback: CallbackQuery, state: FSMContext) -> None:
    if _get(callback.from_user.id, callback.message.chat.id) is None:
        await callback.answer(
            "Документ не найден — отправьте файл заново", show_alert=True
        )
        return
    await state.set_state(DocAskStates.search)
    await callback.answer()
    await callback.message.answer(
        "🔎 Что найти в документе? Напишите запрос (имя, дата, сумма…):"
    )


@router.message(DocAskStates.waiting, F.text)
async def on_doc_question(
    message: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    await state.clear()
    prompt = f"Ответь на вопрос по документу: {message.text}"
    await _run_doc_action(message, session, user, settings, prompt)


@router.message(DocAskStates.search, F.text)
async def on_doc_search(
    message: Message,
    session: "AsyncSession",
    user: User,
    settings: Settings,
    state: FSMContext,
) -> None:
    await state.clear()
    prompt = (
        "Найди в документе информацию по запросу и приведи результат: "
        f"{message.text}"
    )
    await _run_doc_action(message, session, user, settings, prompt)
