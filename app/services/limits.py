"""Пятичасовые и суточные лимиты.

Период лимитов — 5 часов, начинается с первого разрешённого запроса.
Неиспользованные лимиты не накапливаются. Данные хранятся в БД и
переживают перезапуск. Запросы резервируются атомарно до отправки
провайдеру; при ошибке резерв возвращается.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Optional

from sqlalchemy import select, update

from app.config import Settings
from app.database.models import DailyCounter, LimitPeriod, Plan, PlanLimit, User

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

# Пятичасовые категории: имя -> колонка в LimitPeriod
HOURLY_CATEGORIES: dict[str, str] = {
    "messages": "messages_used",
    "photo": "photo_used",
    "docs": "docs_used",
    "image_gen": "image_gen_used",
}

# Суточные категории (сброс 00:00 UTC): имя -> колонка в DailyCounter
DAILY_CATEGORIES: dict[str, str] = {
    "video": "video_used",
    "music": "music_used",
    "sounds": "sounds_used",
    "model3d": "model3d_used",
}

CATEGORY_LABELS: dict[str, str] = {
    "messages": "Сообщения",
    "photo": "Анализ фото",
    "docs": "Документы",
    "image_gen": "Генерация фото",
    "video": "Видео",
    "music": "Музыка",
    "sounds": "Звуки",
    "model3d": "3D-модели",
}

ALL_CATEGORIES = {**HOURLY_CATEGORIES, **DAILY_CATEGORIES}


class LimitExceeded(Exception):
    """Лимит исчерпан или категория отключена для тарифа."""

    def __init__(
        self,
        category: str,
        limit: int,
        retry_at: Optional[datetime] = None,
        daily: bool = False,
        denied: bool = False,
    ):
        self.category = category
        self.limit = limit
        self.retry_at = retry_at
        self.daily = daily
        self.denied = denied  # категория отключена (limit == 0)
        super().__init__(f"Лимит категории {category} исчерпан")


def utcnow() -> datetime:
    return datetime.utcnow()


async def get_plan_limit(session: "AsyncSession", plan: str) -> PlanLimit:
    """Строка лимитов тарифа (или значения по умолчанию FREE)."""
    row = await session.get(PlanLimit, plan)
    if row is None:
        row = await session.get(PlanLimit, Plan.FREE.value)
    if row is None:  # база не засеяна — безопасный минимум
        row = PlanLimit(
            plan=plan, messages=20, photo=2, docs=1, image_gen=1,
            video=0, music=1, sounds=2, model3d=0,
        )
    return row


def limit_value_for(plan_limit: PlanLimit, category: str) -> int:
    """Значение лимита: >0 — квота, 0 — запрещено, -1 — бесконечно."""
    return int(getattr(plan_limit, category, 0))


async def ensure_period(
    session: "AsyncSession", user_id: int, now: Optional[datetime] = None
) -> LimitPeriod:
    """Возвращает активный период, создавая или продлевая его."""
    now = now or utcnow()
    period_end = now + timedelta(hours=5)
    row = (
        await session.execute(
            select(LimitPeriod).where(LimitPeriod.user_id == user_id)
        )
    ).scalar_one_or_none()
    if row is None:
        row = LimitPeriod(
            user_id=user_id,
            period_start=now,
            period_end=period_end,
            messages_used=0,
            photo_used=0,
            docs_used=0,
            image_gen_used=0,
        )
        session.add(row)
        await session.flush()
        return row
    if row.period_end <= now:
        # Новый период: сбрасываем счётчики
        await session.execute(
            update(LimitPeriod)
            .where(LimitPeriod.id == row.id)
            .values(
                period_start=now,
                period_end=period_end,
                messages_used=0,
                photo_used=0,
                docs_used=0,
                image_gen_used=0,
            )
        )
        await session.refresh(row)
    return row


async def reserve(
    session: "AsyncSession",
    user_id: int,
    plan: str,
    category: str,
    now: Optional[datetime] = None,
) -> None:
    """Атомарно резервирует единицу пятичасового лимита.

    Использует UPDATE с условием — атомарность обеспечивает СУБД,
    что защищает от гонки при последнем доступном лимите.
    Повторяет попытку при кратковременной блокировке БД.
    """
    if category not in HOURLY_CATEGORIES:
        raise ValueError(f"Не пятичасовая категория: {category}")

    import asyncio

    last_error: Optional[Exception] = None
    for attempt in range(25):
        try:
            await _reserve_once(session, user_id, plan, category, now)
            return
        except LimitExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 - разбираемся с блокировками
            msg = str(exc).lower()
            if "locked" in msg or "busy" in msg:
                last_error = exc
                try:
                    await session.rollback()
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(0.05 * (attempt + 1))
                continue
            raise
    raise last_error if last_error else RuntimeError("Не удалось зарезервировать лимит")


async def _reserve_once(
    session: "AsyncSession",
    user_id: int,
    plan: str,
    category: str,
    now: Optional[datetime] = None,
) -> None:
    now = now or utcnow()

    plan_limit = await get_plan_limit(session, plan)
    limit = limit_value_for(plan_limit, category)
    if limit == -1:
        await ensure_period(session, user_id, now)  # для отображения периода
        return
    if limit == 0:
        raise LimitExceeded(category, limit, denied=True)

    await ensure_period(session, user_id, now)
    column = HOURLY_CATEGORIES[category]

    result = await session.execute(
        update(LimitPeriod)
        .where(
            LimitPeriod.user_id == user_id,
            LimitPeriod.period_end > now,
            getattr(LimitPeriod, column) < limit,
        )
        .values({column: getattr(LimitPeriod, column) + 1})
    )
    await session.flush()
    if result.rowcount:
        return

    # Не прошло условие — уточняем причину
    row = (
        await session.execute(
            select(LimitPeriod).where(LimitPeriod.user_id == user_id)
        )
    ).scalar_one_or_none()
    if row is not None and row.period_end <= now:
        # Период истёк между операциями — пробуем один раз заново
        await ensure_period(session, user_id, now)
        result = await session.execute(
            update(LimitPeriod)
            .where(
                LimitPeriod.user_id == user_id,
                LimitPeriod.period_end > now,
                getattr(LimitPeriod, column) < limit,
            )
            .values({column: getattr(LimitPeriod, column) + 1})
        )
        await session.flush()
        if result.rowcount:
            return
    used = int(getattr(row, column, 0)) if row is not None else limit
    raise LimitExceeded(category, limit, retry_at=row.period_end if row else None)


async def refund(
    session: "AsyncSession", user_id: int, category: str
) -> None:
    """Возвращает единицу лимита при ошибке (результат не предоставлен)."""
    if category not in HOURLY_CATEGORIES:
        return
    column = HOURLY_CATEGORIES[category]
    await session.execute(
        update(LimitPeriod)
        .where(
            LimitPeriod.user_id == user_id,
            getattr(LimitPeriod, column) > 0,
        )
        .values({column: getattr(LimitPeriod, column) - 1})
    )
    await session.flush()


async def reserve_daily(
    session: "AsyncSession",
    user_id: int,
    plan: str,
    category: str,
    now: Optional[datetime] = None,
) -> None:
    """Резерв суточного лимита (сброс в 00:00 UTC)."""
    if category not in DAILY_CATEGORIES:
        raise ValueError(f"Не суточная категория: {category}")
    now = now or utcnow()
    plan_limit = await get_plan_limit(session, plan)
    limit = limit_value_for(plan_limit, category)
    if limit == -1:
        return
    if limit == 0:
        raise LimitExceeded(category, limit, denied=True, daily=True)

    day = now.date()
    column = DAILY_CATEGORIES[category]
    row = (
        await session.execute(
            select(DailyCounter).where(
                DailyCounter.user_id == user_id, DailyCounter.day == day
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = DailyCounter(
            user_id=user_id, day=day,
            video_used=0, music_used=0, sounds_used=0, model3d_used=0,
        )
        session.add(row)
        await session.flush()
        setattr(row, column, 1)
        await session.flush()
        return
    current = int(getattr(row, column))
    if current >= limit:
        from datetime import time as _time

        retry = datetime.combine(day + timedelta(days=1), _time(0, 0))
        raise LimitExceeded(category, limit, retry_at=retry, daily=True)
    setattr(row, column, current + 1)
    await session.flush()


async def refund_daily(
    session: "AsyncSession", user_id: int, category: str
) -> None:
    """Возвращает суточную единицу при ошибке."""
    if category not in DAILY_CATEGORIES:
        return
    day = utcnow().date()
    column = DAILY_CATEGORIES[category]
    row = (
        await session.execute(
            select(DailyCounter).where(
                DailyCounter.user_id == user_id, DailyCounter.day == day
            )
        )
    ).scalar_one_or_none()
    if row is not None and int(getattr(row, column)) > 0:
        setattr(row, column, int(getattr(row, column)) - 1)
        await session.flush()


@dataclass
class CategoryState:
    category: str
    label: str
    used: int
    limit: int          # -1 = бесконечно, 0 = отключено
    period_end: Optional[datetime]  # когда восстановится (для суток — 00:00 UTC)

    @property
    def remaining(self) -> Optional[int]:
        if self.limit < 0:
            return None
        return max(0, self.limit - self.used)

    @property
    def percent(self) -> Optional[int]:
        if self.limit <= 0:
            return None
        return min(100, int(self.used / self.limit * 100))


async def state(
    session: "AsyncSession", user_id: int, plan: str, now: Optional[datetime] = None
) -> list[CategoryState]:
    """Состояние всех лимитов пользователя для отображения."""
    now = now or utcnow()
    plan_limit = await get_plan_limit(session, plan)
    period = (
        await session.execute(
            select(LimitPeriod).where(LimitPeriod.user_id == user_id)
        )
    ).scalar_one_or_none()
    if period is None or period.period_end <= now:
        period_end = now + timedelta(hours=5)
        hourly_used = {c: 0 for c in HOURLY_CATEGORIES}
    else:
        period_end = period.period_end
        hourly_used = {
            c: int(getattr(period, col)) for c, col in HOURLY_CATEGORIES.items()
        }

    day = now.date()
    daily_row = (
        await session.execute(
            select(DailyCounter).where(
                DailyCounter.user_id == user_id, DailyCounter.day == day
            )
        )
    ).scalar_one_or_none()
    from datetime import time as _time

    day_end = datetime.combine(day + timedelta(days=1), _time(0, 0))
    result: list[CategoryState] = []
    for cat in HOURLY_CATEGORIES:
        result.append(
            CategoryState(
                category=cat,
                label=CATEGORY_LABELS[cat],
                used=hourly_used.get(cat, 0),
                limit=limit_value_for(plan_limit, cat),
                period_end=period_end,
            )
        )
    for cat in DAILY_CATEGORIES:
        used = int(getattr(daily_row, DAILY_CATEGORIES[cat])) if daily_row else 0
        result.append(
            CategoryState(
                category=cat,
                label=CATEGORY_LABELS[cat],
                used=used,
                limit=limit_value_for(plan_limit, cat),
                period_end=day_end,
            )
        )
    return result


def effective_plan(user: Optional[User], settings: Settings) -> Plan:
    """Фактический тариф с учётом OWNER_ID, предпросмотра и срока подписки."""
    if user is None:
        return Plan.FREE
    if settings.owner_id and user.telegram_id == settings.owner_id:
        if user.preview_plan:
            try:
                return Plan(user.preview_plan)
            except ValueError:
                pass
        return Plan.OWNER
    plan_str = (user.plan or Plan.FREE.value).lower()
    if plan_str != Plan.FREE.value:
        if user.plan_expires_at is None or user.plan_expires_at <= utcnow():
            return Plan.FREE  # подписка истекла (дополнительно к планировщику)
    try:
        return Plan(plan_str)
    except ValueError:
        return Plan.FREE
