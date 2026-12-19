"""Служебные настройки в БД (редактируются через админ-панель)."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Optional

from app.database.models import Setting

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession


async def get_raw(session: "AsyncSession", key: str) -> Optional[str]:
    row = await session.get(Setting, key)
    return row.value if row is not None else None


async def get_str(session: "AsyncSession", key: str, default: str = "") -> str:
    value = await get_raw(session, key)
    return default if value is None else value


async def get_bool(session: "AsyncSession", key: str, default: bool = False) -> bool:
    value = await get_raw(session, key)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


async def get_decimal(
    session: "AsyncSession", key: str, default: Decimal = Decimal("0")
) -> Decimal:
    value = await get_raw(session, key)
    if value is None:
        return default
    try:
        return Decimal(value)
    except InvalidOperation:
        return default


async def set_value(
    session: "AsyncSession",
    key: str,
    value: Any,
    updated_by: Optional[int] = None,
) -> None:
    """Сохраняет значение (str/bool/Decimal/int/JSON-совместимое)."""
    if isinstance(value, bool):
        stored = "true" if value else "false"
    elif isinstance(value, (dict, list)):
        stored = json.dumps(value, ensure_ascii=False)
    else:
        stored = str(value)
    row = await session.get(Setting, key)
    if row is None:
        session.add(
            Setting(key=key, value=stored, updated_by=updated_by, updated_at=datetime.utcnow())
        )
    else:
        row.value = stored
        row.updated_by = updated_by
        row.updated_at = datetime.utcnow()
    await session.flush()


async def payments_enabled(session: "AsyncSession") -> bool:
    """Платежи: приоритет у настройки из БД, иначе значение окружения."""
    from app.config import get_settings

    value = await get_raw(session, "payments_enabled")
    if value is None:
        return get_settings().payments_enabled
    return value.lower() in {"1", "true", "yes", "on"}


async def trial_promo_enabled(session: "AsyncSession") -> bool:
    return await get_bool(session, "trial_promo_enabled", default=True)
