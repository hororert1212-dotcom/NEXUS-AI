"""Асинхронные сессии и управление движком базы данных."""

from __future__ import annotations

from typing import AsyncIterator, Optional

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import get_settings
from app.database.base import Base

_engine: Optional[AsyncEngine] = None
_session_factory: Optional[async_sessionmaker[AsyncSession]] = None


def _configure_sqlite(engine: AsyncEngine) -> None:
    """Настройки SQLite: WAL и проверка внешних ключей."""

    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_conn, _record):  # noqa: ANN001
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()


def set_engine(url: str) -> None:
    """Создаёт движок для указанного URL (используется в тестах)."""
    global _engine, _session_factory
    connect_args = {}
    if url.startswith("sqlite"):
        connect_args = {"timeout": 30}
    _engine = create_async_engine(url, future=True, connect_args=connect_args)
    if url.startswith("sqlite"):
        _configure_sqlite(_engine)
    _session_factory = async_sessionmaker(_engine, expire_on_commit=False)


def get_engine() -> AsyncEngine:
    """Возвращает глобальный движок (создаёт при первом обращении)."""
    if _engine is None:
        set_engine(get_settings().database_url)
    assert _engine is not None
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Возвращает фабрику сессий."""
    if _session_factory is None:
        get_engine()
    assert _session_factory is not None
    return _session_factory


def create_session() -> AsyncSession:
    """Создаёт новую сессию."""
    return get_session_factory()()


async def init_db(url: Optional[str] = None) -> None:
    """Создаёт таблицы (для прототипа — при старте; Alembic — для миграций)."""
    if url:
        set_engine(url)
    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def dispose_db() -> None:
    """Закрывает движок (перезапуск, тесты)."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


async def session_scope() -> AsyncIterator[AsyncSession]:
    """Контекстный менеджер сессии с авто-коммитом/откатом."""
    session = create_session()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()
