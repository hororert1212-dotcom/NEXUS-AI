"""Однократный бонус внутреннего баланса для новых и прежних пользователей."""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.database.models import CreditTransaction, TxKind, User, WelcomeBonusGrant

AMOUNT = Decimal('3000')  # Эквивалент 1 ⭐ в отображении, не перевод Telegram Stars.
REASON = 'Приветственный бонус (3000 NC)'


async def grant(session, user_id: int) -> bool:
    """Атомарно начисляет бонус и запись в журнале; коммит выполняет вызывающий код."""
    dialect = session.get_bind().dialect.name
    insert = {'sqlite': sqlite_insert, 'postgresql': pg_insert}.get(dialect)
    if insert is None:
        raise RuntimeError('Приветственный бонус поддерживает только SQLite и PostgreSQL.')
    result = await session.execute(
        insert(WelcomeBonusGrant).values(user_id=user_id, created_at=datetime.utcnow())
        .on_conflict_do_nothing(index_elements=['user_id']).returning(WelcomeBonusGrant.user_id)
    )
    if result.scalar_one_or_none() is None:
        return False
    balance = (await session.execute(
        update(User).where(User.telegram_id == user_id)
        .values(credits=User.credits + AMOUNT)
        .returning(User.credits).execution_options(synchronize_session=False)
    )).scalar_one()
    session.add(CreditTransaction(user_id=user_id, delta=AMOUNT, balance_after=balance,
                                  kind=TxKind.ACCRUAL.value, reason=REASON))
    await session.flush()
    user = await session.get(User, user_id)
    if user is not None:
        await session.refresh(user, ['credits'])
    return True


async def grant_existing(session_factory, batch_size: int = 200) -> int:
    """До начала polling начисляет бонус всем ранее зарегистрированным пользователям."""
    total = 0
    while True:
        async with session_factory() as session:
            ids = (await session.execute(
                select(User.telegram_id).outerjoin(WelcomeBonusGrant, User.telegram_id == WelcomeBonusGrant.user_id)
                .where(WelcomeBonusGrant.user_id.is_(None)).order_by(User.telegram_id).limit(batch_size)
            )).scalars().all()
            if not ids:
                return total
            for user_id in ids:
                total += bool(await grant(session, user_id))
            await session.commit()
