"""Групповая память: изоляция участника, предел размера и явная очистка."""
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.database.models import Dialog, DialogMessage, GroupDialog, GroupDuelMemory, GroupPreferences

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
    await session.flush()
