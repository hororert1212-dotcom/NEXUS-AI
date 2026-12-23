"""Репозиторий диалогов и истории сообщений."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Optional

from sqlalchemy import delete, exists, select

from app.database.models import AIModel, Dialog, DialogMessage, GroupDialog, GroupDuelMemory, User

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession


async def get_active_dialog(
    session: "AsyncSession", user_id: int, create: bool = True
) -> Optional[Dialog]:
    """Активный диалог пользователя (создаёт при create=True)."""
    user = await session.get(User, user_id)
    if user is not None and user.active_dialog_id:
        dialog = await session.get(Dialog, user.active_dialog_id)
        if dialog is not None:
            return dialog
    if not create:
        return None
    return await create_dialog(session, user_id)


async def create_dialog(
    session: "AsyncSession", user_id: int, title: str = "Новый диалог"
) -> Dialog:
    default_slug = (await session.execute(
        select(AIModel.slug).where(AIModel.is_default.is_(True), AIModel.enabled.is_(True))
        .order_by(AIModel.priority, AIModel.id).limit(1)
    )).scalar_one_or_none()
    from app.services.settings_service import get_raw
    personal_default = await get_raw(session, f"personal_default_model:{user_id}")
    if personal_default == "auto":
        default_slug = None
    elif personal_default and personal_default.startswith("slug:"):
        # Сохраняем ID модели даже при её удалении: запрос не подменится на AUTO.
        default_slug = personal_default[5:]
    dialog = Dialog(user_id=user_id, title=title, model_slug=default_slug, created_at=datetime.utcnow())
    session.add(dialog)
    await session.flush()
    user = await session.get(User, user_id)
    if user is not None:
        user.active_dialog_id = dialog.id
    return dialog


async def list_dialogs(
    session: "AsyncSession", user_id: int, limit: int = 10
) -> list[Dialog]:
    stmt = (
        select(Dialog)
        .where(Dialog.user_id == user_id, ~exists().where(GroupDialog.dialog_id == Dialog.id))
        .order_by(Dialog.updated_at.desc())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars())


async def rename_dialog(
    session: "AsyncSession", dialog_id: int, title: str
) -> Optional[Dialog]:
    dialog = await session.get(Dialog, dialog_id)
    if dialog is not None:
        dialog.title = title[:120]
        dialog.updated_at = datetime.utcnow()
    return dialog


async def delete_dialog(session: "AsyncSession", dialog_id: int) -> None:
    await session.execute(delete(Dialog).where(Dialog.id == dialog_id))
    await session.flush()


async def append_message(
    session: "AsyncSession",
    dialog_id: int,
    role: str,
    content: str,
    model_slug: Optional[str] = None,
    tokens_in: int = 0,
    tokens_out: int = 0,
    credits_spent: Decimal = Decimal("0"),
) -> DialogMessage:
    msg = DialogMessage(
        dialog_id=dialog_id,
        role=role,
        content=content,
        model_slug=model_slug,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        credits_spent=credits_spent,
        created_at=datetime.utcnow(),
    )
    session.add(msg)
    dialog = await session.get(Dialog, dialog_id)
    if dialog is not None:
        dialog.updated_at = datetime.utcnow()
    return msg


async def get_history(
    session: "AsyncSession", dialog_id: int, limit: int = 50
) -> list[DialogMessage]:
    stmt = (
        select(DialogMessage)
        .where(DialogMessage.dialog_id == dialog_id)
        .order_by(DialogMessage.id.desc())
        .limit(limit)
    )
    msgs = list((await session.execute(stmt)).scalars())
    msgs.reverse()
    return msgs


async def delete_user_dialogs(session: "AsyncSession", user_id: int) -> int:
    """Полное удаление истории диалогов пользователя (GDPR-функция)."""
    dialog_ids = (
        (await session.execute(select(Dialog.id).where(Dialog.user_id == user_id)))
        .scalars()
        .all()
    )
    if dialog_ids:
        await session.execute(
            delete(DialogMessage).where(DialogMessage.dialog_id.in_(list(dialog_ids)))
        )
    from app.database.models import GroupArchiveEntry
    await session.execute(delete(GroupArchiveEntry).where(GroupArchiveEntry.user_id == user_id))
    await session.execute(delete(GroupDuelMemory).where(GroupDuelMemory.user_id == user_id))
    await session.execute(delete(Dialog).where(Dialog.user_id == user_id))
    from app.database.models import User

    user = await session.get(User, user_id)
    if user is not None:
        user.active_dialog_id = None
    await session.flush()
    return len(list(dialog_ids))
