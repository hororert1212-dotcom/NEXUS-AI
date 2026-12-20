"""Явное подтверждение Telegram-аккаунта в личной переписке с ботом."""
from datetime import datetime

from sqlalchemy.exc import IntegrityError

from app.database.models import GroupAccountLink


async def link_private_account(session, user_id: int) -> None:
    if await session.get(GroupAccountLink, user_id) is not None:
        return
    try:
        async with session.begin_nested():
            session.add(GroupAccountLink(user_id=user_id, created_at=datetime.utcnow()))
            await session.flush()
    except IntegrityError:
        # Другой одновременный /start уже создал связь.
        pass
