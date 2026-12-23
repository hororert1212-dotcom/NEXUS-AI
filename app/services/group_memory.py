"""Групповая память: изоляция участника, предел размера и явная очистка."""
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.database.models import Dialog, DialogMessage, GroupDialog, GroupDuelMemory, GroupPreferences, GroupArchiveEntry

MEMORY_ROWS = 12
MEMORY_CONTEXT_ROWS = 6
MEMORY_CONTENT_LIMIT = 1000
STYLES = {
    "normal": ("Обычный", "Отвечай ясно и по делу."),
    "friendly": ("Дружелюбный", "Отвечай дружелюбно и естественно, без лишних вступлений."),
    "concise": ("Краткий", "Отвечай максимально кратко и по существу."),
}
LENGTHS = {"standard": ("По умолчанию", None), "short": ("Короткий", 256),
           "medium": ("Средний", 700), "long": ("Подробный", 1500)}
DUEL_LENGTHS = {"standard": 400, "short": 150, "medium": 300, "long": 400}


def memory_on(prefs) -> bool:
    return prefs is None or prefs.memory_enabled


def style_instruction(prefs) -> str:
    return STYLES.get(prefs.style if prefs else "normal", STYLES["normal"])[1]


def length_limit(prefs):
    return LENGTHS.get(prefs.length if prefs else "standard", LENGTHS["standard"])[1]


async def get_or_create_preferences(session, user_id: int) -> GroupPreferences:
    item = await session.get(GroupPreferences, user_id)
    if item is not None:
        return item
    try:
        async with session.begin_nested():
            item = GroupPreferences(user_id=user_id, style="normal", length="standard", memory_enabled=True)
            session.add(item)
            await session.flush()
        return item
    except IntegrityError:
        return await session.get(GroupPreferences, user_id)


async def previous_duel_turns(session, chat_id: int, user_id: int) -> list[GroupDuelMemory]:
    rows = (await session.execute(
        select(GroupDuelMemory).where(GroupDuelMemory.chat_id == chat_id, GroupDuelMemory.user_id == user_id)
        .order_by(GroupDuelMemory.id.desc()).limit(MEMORY_CONTEXT_ROWS)
    )).scalars().all()
    return list(reversed(rows))


async def save_duel_turn(session, chat_id: int, user_id: int, topic: str, speaker: str, content: str) -> None:
    session.add(GroupDuelMemory(chat_id=chat_id, user_id=user_id, topic=topic[:500],
                                speaker=speaker[:120], content=content[:MEMORY_CONTENT_LIMIT]))
    await session.flush()
    old_ids = (await session.execute(
        select(GroupDuelMemory.id).where(GroupDuelMemory.chat_id == chat_id, GroupDuelMemory.user_id == user_id)
        .order_by(GroupDuelMemory.id.desc()).offset(MEMORY_ROWS)
    )).scalars().all()
    if old_ids:
        await session.execute(delete(GroupDuelMemory).where(GroupDuelMemory.id.in_(old_ids)))


async def clear_user_group_memory(session, user_id: int) -> None:
    """Удаляет групповую историю всех групп пользователя, не затрагивая личные чаты."""
    ids = list((await session.execute(select(GroupDialog.dialog_id).where(GroupDialog.user_id == user_id))).scalars())
    if ids:
        await session.execute(delete(DialogMessage).where(DialogMessage.dialog_id.in_(ids)))
        await session.execute(delete(GroupDialog).where(GroupDialog.user_id == user_id))
        await session.execute(delete(Dialog).where(Dialog.id.in_(ids), Dialog.user_id == user_id))
    await session.execute(delete(GroupDuelMemory).where(GroupDuelMemory.user_id == user_id))
    await session.execute(delete(GroupArchiveEntry).where(GroupArchiveEntry.user_id == user_id))
    await session.flush()


async def group_memory_user_ids(session, chat_id: int) -> set[int]:
    """Участники, у которых есть сохранённая память в указанной группе."""
    dialog_users = (await session.execute(select(GroupDialog.user_id).where(GroupDialog.chat_id == chat_id))).scalars().all()
    duel_users = (await session.execute(select(GroupDuelMemory.user_id).where(GroupDuelMemory.chat_id == chat_id))).scalars().all()
    return set(dialog_users) | set(duel_users)


async def clear_group_memory(session, chat_id: int, user_id: int | None = None) -> None:
    """Очистить одну группу, не касаясь личных диалогов и других групп."""
    group_filter = [GroupDialog.chat_id == chat_id]
    duel_filter = [GroupDuelMemory.chat_id == chat_id]
    if user_id is not None:
        group_filter.append(GroupDialog.user_id == user_id)
        duel_filter.append(GroupDuelMemory.user_id == user_id)
    # Удаляем только диалоги, чьё владение подтверждено обеими таблицами.
    ids = list((await session.execute(
        select(GroupDialog.dialog_id).join(Dialog, (Dialog.id == GroupDialog.dialog_id) & (Dialog.user_id == GroupDialog.user_id))
        .where(*group_filter)
    )).scalars())
    for start in range(0, len(ids), 400):
        batch = ids[start:start + 400]
        await session.execute(delete(DialogMessage).where(DialogMessage.dialog_id.in_(batch)))
        await session.execute(delete(GroupDialog).where(*group_filter, GroupDialog.dialog_id.in_(batch)))
        await session.execute(delete(Dialog).where(Dialog.id.in_(batch)))
    await session.execute(delete(GroupDuelMemory).where(*duel_filter))
    archive_filter = [GroupArchiveEntry.chat_id == chat_id]
    if user_id is not None:
        archive_filter.append(GroupArchiveEntry.user_id == user_id)
    await session.execute(delete(GroupArchiveEntry).where(*archive_filter))
    await session.flush()
