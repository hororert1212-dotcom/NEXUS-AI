"""История диалогов: контекст для провайдера, управление диалогами."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Optional

from sqlalchemy import select

from app.ai.providers.base import ChatMessage, ContentPart
from app.database.models import Dialog, DialogMessage, User

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

SYSTEM_PROMPT = (
    "Ты — NEXUS AI, полезный и дружелюбный ассистент. "
    "Отвечай на языке пользователя. Излагай мысли ясно и по делу. "
    "Если просят код — оформляй его в блоки кода."
)

# Для явно выбранного дерзкого персонажа не противоречим стилю требованием дружелюбия.
BOLD_SYSTEM_PROMPT = (
    "Ты — NEXUS AI. Отвечай на языке пользователя и следуй выбранному стилю. "
    "Излагай мысли ясно и по делу. Если просят код — оформляй его в блоки кода."
)


async def get_or_create_active(
    session: "AsyncSession", user: User
) -> Dialog:
    """Активный диалог пользователя (создаётся автоматически)."""
    from app.database.repositories import dialogs as dialogs_repo

    if user.active_dialog_id:
        dialog = await session.get(Dialog, user.active_dialog_id)
        if dialog is not None:
            return dialog
    return await dialogs_repo.create_dialog(session, user.telegram_id)


async def new_dialog(
    session: "AsyncSession", user: User, title: str = "Новый диалог"
) -> Dialog:
    from app.database.repositories import dialogs as dialogs_repo

    return await dialogs_repo.create_dialog(session, user.telegram_id, title)


async def switch_dialog(
    session: "AsyncSession", user: User, dialog_id: int
) -> Optional[Dialog]:
    dialog = await session.get(Dialog, dialog_id)
    if dialog is None or dialog.user_id != user.telegram_id:
        return None
    from app.database.models import GroupDialog
    group_dialog = (await session.execute(
        select(GroupDialog.id).where(GroupDialog.dialog_id == dialog.id).limit(1)
    )).scalar_one_or_none()
    if group_dialog is not None:
        return None
    user.active_dialog_id = dialog.id
    await session.flush()
    return dialog


def trim_group_context(messages: list[ChatMessage], byte_limit: int = 6000, max_items: int = 8) -> list[ChatMessage]:
    """Обрезает только старую групповую историю; системный и текущий запрос остаются целыми."""
    if len(messages) < 3:
        return messages
    selected = []
    remaining = byte_limit
    for item in reversed(messages[1:-1][-max_items:]):
        if not isinstance(item.content, str):
            break
        if remaining <= 0:
            break
        # Обрезаем лишь копию старой реплики, а не хранимый текст или новый вопрос.
        content = item.content.encode('utf-8')[:min(1600, remaining)].decode('utf-8', errors='ignore')
        if not content:
            break
        selected.append(ChatMessage(role=item.role, content=content))
        remaining -= len(content.encode('utf-8'))
    return [messages[0], *reversed(selected), messages[-1]]


async def build_messages(
    session: "AsyncSession",
    dialog: Dialog,
    user_text: str,
    max_history: int = 20,
) -> list[ChatMessage]:
    """Собирает сообщения для провайдера: system + история + запрос."""
    from app.database.repositories import dialogs as dialogs_repo

    messages: list[ChatMessage] = [ChatMessage(role="system", content=SYSTEM_PROMPT)]
    history = await dialogs_repo.get_history(session, dialog.id, limit=max_history)
    for item in history:
        if item.role in {"user", "assistant"} and item.content:
            messages.append(ChatMessage(role=item.role, content=item.content))
    messages.append(ChatMessage(role="user", content=user_text))
    return messages


async def append_exchange(
    session: "AsyncSession",
    dialog: Dialog,
    user_text: str,
    assistant_text: str,
    *,
    model_slug: Optional[str] = None,
    tokens_in: int = 0,
    tokens_out: int = 0,
    credits_spent: Decimal = Decimal("0"),
) -> None:
    """Сохраняет обмен репликами в историю."""
    from app.database.repositories import dialogs as dialogs_repo

    await dialogs_repo.append_message(
        session, dialog.id, "user", user_text, model_slug=model_slug
    )
    await dialogs_repo.append_message(
        session,
        dialog.id,
        "assistant",
        assistant_text,
        model_slug=model_slug,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        credits_spent=credits_spent,
    )
    if dialog.title in {"Новый диалог", ""} and user_text.strip():
        dialog.title = user_text.strip().replace("\n", " ")[:60]
    await session.flush()


async def list_dialogs(
    session: "AsyncSession", user_id: int, limit: int = 10
) -> list[Dialog]:
    from app.database.repositories import dialogs as dialogs_repo

    return await dialogs_repo.list_dialogs(session, user_id, limit=limit)


async def vision_user_text(prompt: str) -> str:
    """Текстовое представление запроса с изображением для истории."""
    return f"[Изображение] {prompt}".strip()
