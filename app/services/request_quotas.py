"""Атомарные ограничения попыток по API и пользователю за 5 часов."""
from datetime import datetime, timedelta
from sqlalchemy import update, or_, case
from app.database.models import RequestQuota
from app.services.settings_service import get_raw


class QuotaExceeded(Exception):
    pass


async def reserve(session, provider_id: int, user_id: int, *, owner: bool = False):
    now = datetime.utcnow()
    keys = [f"api:{provider_id}"] + ([] if owner else [f"user:{user_id}"])
    configured = []
    for key in keys:
        raw = await get_raw(session, f"request_limit:{key}")
        if raw is None or raw == "-1":
            continue
        limit = int(raw)
        if limit <= 0:
            raise QuotaExceeded(key)
        configured.append((key, limit))
    if not configured:
        return
    # Сначала запись, не чтение счётчика: SQLite WAL не позволяет безопасно
    # повысить старый read snapshot до записи при конкурентных транзакциях.
    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    elif dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        raise RuntimeError("Квоты поддерживают SQLite и PostgreSQL")
    async with session.begin_nested():
        for key, limit in configured:
            stmt = insert(RequestQuota).values(key=key, period_end=now + timedelta(hours=5), used=0)
            await session.execute(stmt.on_conflict_do_nothing(index_elements=["key"]))
            expired = RequestQuota.period_end <= now
            result = await session.execute(update(RequestQuota).where(
                RequestQuota.key == key, or_(expired, RequestQuota.used < limit)
            ).values(
                used=case((expired, 1), else_=RequestQuota.used + 1),
                period_end=case((expired, now + timedelta(hours=5)), else_=RequestQuota.period_end),
            ).execution_options(synchronize_session=False))
            if not result.rowcount:
                raise QuotaExceeded(key)
