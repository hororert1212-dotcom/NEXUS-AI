"""Репозиторий пользователей."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Optional

from sqlalchemy import String, func, or_, select
from sqlalchemy.exc import IntegrityError

from app.core.permissions import Role
from app.database.models import Plan, User

if TYPE_CHECKING:  # pragma: no cover
    from aiogram.types import User as TgUser
    from sqlalchemy.ext.asyncio import AsyncSession


async def get_user(session: "AsyncSession", telegram_id: int) -> Optional[User]:
    return await session.get(User, telegram_id)


async def get_or_create_user(
    session: "AsyncSession", tg_user: "TgUser"
) -> tuple[User, bool]:
    """Возвращает пользователя; создаёт при первом обращении."""
    user = await session.get(User, tg_user.id)
    if user is not None:
        user.last_active_at = datetime.utcnow()
        # Синхронизируем отображаемые имя/username
        if tg_user.username and user.username != tg_user.username:
            user.username = tg_user.username
        if tg_user.first_name and user.first_name != tg_user.first_name:
            user.first_name = tg_user.first_name
        if tg_user.last_name is not None and user.last_name != tg_user.last_name:
            user.last_name = tg_user.last_name
        return user, False

    user = User(
        telegram_id=tg_user.id,
        username=tg_user.username,
        first_name=tg_user.first_name,
        last_name=tg_user.last_name,
        language_code=tg_user.language_code,
        role=Role.USER.value,
        plan=Plan.FREE.value,
        credits=Decimal("0"),
        created_at=datetime.utcnow(),
        last_active_at=datetime.utcnow(),
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError:
        # Гонка: параллельный update (aiogram обрабатывает апдейты
        # одновременно, особенно при рестарте с накопленной очередью)
        # уже успел вставить этого пользователя. Возвращаем существующего.
        await session.rollback()
        existing = await session.get(User, tg_user.id)
        if existing is None:
            raise
        return existing, False
    return user, True


async def set_role(session: "AsyncSession", telegram_id: int, role: Role) -> None:
    user = await session.get(User, telegram_id)
    if user is not None:
        user.role = role.value


async def search_users(
    session: "AsyncSession",
    query: Optional[str] = None,
    plan: Optional[str] = None,
    blocked: Optional[bool] = None,
    offset: int = 0,
    limit: int = 8,
) -> list[User]:
    """Поиск/фильтрация пользователей для админ-панели."""
    stmt = select(User)
    if query:
        q = query.strip().lower()
        like = f"%{q}%"
        stmt = stmt.where(
            or_(
                func.cast(User.telegram_id, String()).like(like),
                func.lower(User.username).like(like),
                func.lower(User.first_name).like(like),
                func.lower(User.last_name).like(like),
            )
        )
    if plan:
        stmt = stmt.where(User.plan == plan)
    if blocked is not None:
        now = datetime.utcnow()
        if blocked:
            stmt = stmt.where(User.blocked_until > now)
        else:
            stmt = stmt.or_(User.blocked_until.is_(None), User.blocked_until <= now)
    stmt = stmt.order_by(User.created_at.desc()).offset(offset).limit(limit)
    return list((await session.execute(stmt)).scalars())


async def count_users(session: "AsyncSession", plan: Optional[str] = None) -> int:
    stmt = select(func.count(User.telegram_id))
    if plan:
        stmt = stmt.where(User.plan == plan)
    return int((await session.execute(stmt)).scalar() or 0)


async def count_active_since(session: "AsyncSession", since: datetime) -> int:
    stmt = select(func.count(User.telegram_id)).where(User.last_active_at >= since)
    return int((await session.execute(stmt)).scalar() or 0)

