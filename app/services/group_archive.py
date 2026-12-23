"""Архив обращений в группах; сроки задаются тарифом автора при сохранении."""
from calendar import monthrange
from datetime import datetime, timedelta
from sqlalchemy import delete, or_, select
from app.database.models import GroupArchiveEntry


def subscription_plan(user, now: datetime | None = None) -> str:
    """Используем купленный тариф автора, а не административные привилегии."""
    plan = (user.plan or 'free').lower()
    if plan not in {'trial', 'premium', 'pro'}:
        return 'free'
    if user.plan_expires_at is None or user.plan_expires_at <= (now or datetime.utcnow()):
        return 'free'
    return plan


def expiration(created: datetime, plan: str) -> datetime:
    if plan == 'pro':
        month_index = created.year * 12 + created.month - 1 + 6
        year, month_index = divmod(month_index, 12)
        month = month_index + 1
        return created.replace(year=year, month=month, day=min(created.day, monthrange(year, month)[1]))
    days = {'free': 2, 'trial': 7, 'premium': 30}.get(plan, 2)
    return created + timedelta(days=days)


async def save(session, chat_id: int, user_id: int, question: str, answer: str, plan: str) -> None:
    now = datetime.utcnow()
    session.add(GroupArchiveEntry(chat_id=chat_id, user_id=user_id, question=question,
                                  answer=answer, created_at=now, expires_at=expiration(now, plan)))
    await session.flush()


async def search(session, chat_id: int, query: str = '', day=None, limit=3, offset=0):
    now = datetime.utcnow()
    stmt = select(GroupArchiveEntry).where(GroupArchiveEntry.chat_id == chat_id,
                                            GroupArchiveEntry.expires_at > now)
    if query:
        stmt = stmt.where(or_(GroupArchiveEntry.question.contains(query, autoescape=True),
                              GroupArchiveEntry.answer.contains(query, autoescape=True)))
    if day:
        start = datetime.combine(day, datetime.min.time())
        stmt = stmt.where(GroupArchiveEntry.created_at >= start, GroupArchiveEntry.created_at < start + timedelta(days=1))
    return list((await session.execute(stmt.order_by(GroupArchiveEntry.created_at.desc(),
                                                     GroupArchiveEntry.id.desc()).offset(offset).limit(limit))).scalars())


async def prune(session) -> None:
    await session.execute(delete(GroupArchiveEntry).where(GroupArchiveEntry.expires_at <= datetime.utcnow()))


# Старые записи контекста не имеют зафиксированного тарифа. Для них используется
# текущая подписка автора; после понижения тарифа срок может уменьшиться.
_context_cursors = {'dialog': 0, 'duel': 0}


async def prune_context(session, now: datetime | None = None) -> None:
    """Ограниченно просматривает групповой контекст, не касаясь личных диалогов."""
    from app.database.models import DialogMessage, GroupDialog, GroupDuelMemory, User
    now = now or datetime.utcnow()
    for kind in ('dialog', 'duel'):
        if kind == 'dialog':
            stmt = (select(DialogMessage.id, DialogMessage.created_at, User)
                    .join(GroupDialog, GroupDialog.dialog_id == DialogMessage.dialog_id)
                    .join(User, User.telegram_id == GroupDialog.user_id)
                    .where(DialogMessage.id > _context_cursors[kind])
                    .order_by(DialogMessage.id).limit(500))
            model = DialogMessage
        else:
            stmt = (select(GroupDuelMemory.id, GroupDuelMemory.created_at, User)
                    .join(User, User.telegram_id == GroupDuelMemory.user_id)
                    .where(GroupDuelMemory.id > _context_cursors[kind])
                    .order_by(GroupDuelMemory.id).limit(500))
            model = GroupDuelMemory
        rows = (await session.execute(stmt)).all()
        expired = [row.id for row in rows if expiration(row.created_at, subscription_plan(row.User, now)) <= now]
        if expired:
            await session.execute(delete(model).where(model.id.in_(expired)))
        _context_cursors[kind] = rows[-1].id if len(rows) == 500 else 0
