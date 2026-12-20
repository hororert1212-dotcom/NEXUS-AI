"""Передача истории личного диалога модели; сохранение истории отдельно."""
from app.services import settings_service


def _key(user_id: int) -> str:
    return f"personal_memory_enabled:{user_id}"


async def enabled(session, user_id: int) -> bool:
    return await settings_service.get_bool(session, _key(user_id), default=True)


async def set_enabled(session, user_id: int, value: bool) -> None:
    await settings_service.set_value(session, _key(user_id), value, updated_by=user_id)
