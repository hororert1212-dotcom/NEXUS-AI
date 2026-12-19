"""Тесты пятичасовой системы лимитов (п. 9–12 чек-листа)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from app.services import limits as limits_service


async def _count(session, user_id: int, category: str) -> int:
    from app.database.models import LimitPeriod
    from sqlalchemy import select

    row = (
        await session.execute(
            select(LimitPeriod).where(LimitPeriod.user_id == user_id)
        )
    ).scalar_one_or_none()
    if row is None:
        return 0
    return int(getattr(row, limits_service.HOURLY_CATEGORIES[category]))


async def test_limit_restores_after_5_hours(session, user_factory, settings):
    """9. Восстановление лимита через 5 часов."""
    user = await user_factory(user_id=1001)
    t0 = datetime.utcnow()

    # Исчерпываем FREE-лимит сообщений (20)
    for i in range(20):
        await limits_service.reserve(session, user.telegram_id, "free", "messages", now=t0)
    await session.commit()
    with pytest.raises(limits_service.LimitExceeded):
        await limits_service.reserve(session, user.telegram_id, "free", "messages", now=t0)

    # Через 4 часа — лимит ещё не восстановился
    with pytest.raises(limits_service.LimitExceeded):
        await limits_service.reserve(
            session, user.telegram_id, "free", "messages",
            now=t0 + timedelta(hours=4),
        )

    # Через 5 часов + минута — новый период
    await limits_service.reserve(
        session, user.telegram_id, "free", "messages",
        now=t0 + timedelta(hours=5, minutes=1),
    )
    await session.commit()
    assert await _count(session, user.telegram_id, "messages") == 1


async def test_limits_persist_after_restart(db, settings):
    """10. Лимиты сохраняются после перезапуска (новое подключение к БД)."""
    from app.database.seed import seed_database
    from app.database.session import create_session, set_engine

    async with create_session() as session:
        from app.database.models import User
        from datetime import datetime as dt
        from decimal import Decimal

        user = User(
            telegram_id=2002, first_name="R", credits=Decimal("0"),
            created_at=dt.utcnow(), last_active_at=dt.utcnow(),
        )
        session.add(user)
        await session.flush()
        t0 = datetime.utcnow()
        for _ in range(5):
            await limits_service.reserve(session, 2002, "free", "messages", now=t0)
        await session.commit()

    # «Перезапуск»: закрываем движок и подключаемся заново к тому же файлу
    from app.database.session import dispose_db

    url = db
    await dispose_db()
    set_engine(url)
    from app.database.session import init_db

    await init_db()

    async with create_session() as session:
        used = await _count(session, 2002, "messages")
        assert used == 5  # состояние пережило перезапуск
        # И период тоже на месте
        from app.database.models import LimitPeriod
        from sqlalchemy import select

        row = (
            await session.execute(
                select(LimitPeriod).where(LimitPeriod.user_id == 2002)
            )
        ).scalar_one()
        assert row.period_end > datetime.utcnow()


async def test_parallel_requests_on_last_limit(session, user_factory, settings):
    """11. Параллельные запросы на последний доступный лимит."""
    from app.database.session import create_session

    user = await user_factory(user_id=1003)
    t0 = datetime.utcnow()
    # Оставляем1 из 20
    for _ in range(19):
        await limits_service.reserve(session, user.telegram_id, "free", "messages", now=t0)
    await session.commit()

    results: list[bool] = []

    async def attempt() -> None:
        async with create_session() as s:
            try:
                await limits_service.reserve(
                    s, user.telegram_id, "free", "messages", now=t0
                )
                await s.commit()
                results.append(True)
            except limits_service.LimitExceeded:
                await s.rollback()
                results.append(False)

    await asyncio.gather(*[attempt() for _ in range(5)])

    # Ровно один победитель
    assert results.count(True) == 1, results
    assert results.count(False) == 4


async def test_refund_returns_limit(session, user_factory, settings):
    """12. Возврат резерва при ошибке провайдера."""
    user = await user_factory(user_id=1004)
    t0 = datetime.utcnow()
    await limits_service.reserve(session, user.telegram_id, "free", "messages", now=t0)
    await session.commit()
    assert await _count(session, user.telegram_id, "messages") == 1

    await limits_service.refund(session, user.telegram_id, "messages")
    await session.commit()
    assert await _count(session, user.telegram_id, "messages") == 0

    # Можно снова резервировать
    await limits_service.reserve(session, user.telegram_id, "free", "messages", now=t0)
    await session.commit()
    assert await _count(session, user.telegram_id, "messages") == 1


async def test_denied_category_for_free(session, user_factory, settings):
    """Категория с лимитом 0 запрещена (видео на FREE)."""
    user = await user_factory(user_id=1005)
    with pytest.raises(limits_service.LimitExceeded) as exc:
        await limits_service.reserve_daily(session, user.telegram_id, "free", "video")
    assert exc.value.denied is True


async def test_daily_limit_resets(session, user_factory, settings):
    """Суточный лимит: TRIAL — 1 видео в сутки."""
    user = await user_factory(user_id=1006, plan="trial")
    await limits_service.reserve_daily(session, user.telegram_id, "trial", "video")
    await session.commit()
    with pytest.raises(limits_service.LimitExceeded) as exc:
        await limits_service.reserve_daily(session, user.telegram_id, "trial", "video")
    assert exc.value.daily is True


async def test_owner_unlimited(session, user_factory, settings):
    """OWNER: бесконечные лимиты (счётчик не тратится)."""
    owner = await user_factory(user_id=settings.owner_id)
    t0 = datetime.utcnow()
    for _ in range(30):  # больше FREE-лимита — не должно упасть
        await limits_service.reserve(session, owner.telegram_id, "owner", "messages", now=t0)
    await session.commit()
    # Период создан для отображения, но счётчик не расходуется
    assert await _count(session, owner.telegram_id, "messages") == 0

    # И можно ещё сколько угодно
    for _ in range(100):
        await limits_service.reserve(session, owner.telegram_id, "owner", "messages", now=t0)
    await session.commit()
    assert await _count(session, owner.telegram_id, "messages") == 0


async def test_no_accumulation_of_unused_limits(session, user_factory, settings):
    """Неиспользованные лимиты не накапливаются между периодами."""
    user = await user_factory(user_id=1007)
    t0 = datetime.utcnow()
    # Потратили 5 в первом периоде
    for _ in range(5):
        await limits_service.reserve(session, user.telegram_id, "free", "messages", now=t0)
    await session.commit()
    # Новый период: счётчик обнуляется (не 15 остатка, а 20 заново)
    t1 = t0 + timedelta(hours=5, minutes=1)
    for _ in range(20):
        await limits_service.reserve(session, user.telegram_id, "free", "messages", now=t1)
    await session.commit()
    assert await _count(session, user.telegram_id, "messages") == 20
