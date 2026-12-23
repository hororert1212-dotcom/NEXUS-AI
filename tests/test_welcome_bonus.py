"""Приветственный бонус — только внутренние кредиты и не более одного начисления."""
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.database.models import CreditTransaction, User, WelcomeBonusGrant
from app.database.session import create_session
from app.services.welcome_bonus import AMOUNT, grant, grant_existing


async def test_new_user_and_existing_user_are_granted_once(session, user_factory):
    user = await user_factory(user_id=88801, credits='17')
    assert await grant(session, user.telegram_id)
    assert user.credits == Decimal('3017')
    assert not await grant(session, user.telegram_id)
    await session.commit()
    txs = (await session.execute(select(CreditTransaction).where(CreditTransaction.user_id == user.telegram_id))).scalars().all()
    assert len(txs) == 1 and txs[0].delta == AMOUNT and txs[0].balance_after == Decimal('3017')
    assert await session.get(WelcomeBonusGrant, user.telegram_id)


async def test_bonus_and_marker_roll_back_together(session, user_factory):
    user = await user_factory(user_id=88802, credits='10')
    assert await grant(session, user.telegram_id)
    await session.rollback()
    assert (await session.get(User, 88802)).credits == Decimal('10')
    assert await session.get(WelcomeBonusGrant, 88802) is None
    assert await grant(session, 88802)


async def test_existing_users_granted_in_batches_once(session, user_factory):
    await user_factory(user_id=88803, credits='8')
    await user_factory(user_id=88804, credits='0')
    assert await grant_existing(create_session, batch_size=1) == 2
    assert await grant_existing(create_session, batch_size=1) == 0
    session.expire_all()
    assert (await session.get(User, 88803)).credits == Decimal('3008')
    assert (await session.get(User, 88804)).credits == Decimal('3000')


async def test_auth_registration_grants_once(db, tg_user_factory, settings):
    from types import SimpleNamespace
    from app.middlewares.auth import AuthMiddleware
    event = SimpleNamespace(from_user=tg_user_factory(user_id=88805))
    handler = AsyncMock(return_value=None)
    await AuthMiddleware()(handler, event, {})
    await AuthMiddleware()(handler, event, {})
    async with create_session() as session:
        user = await session.get(User, 88805)
        assert user.credits == AMOUNT
        assert len((await session.execute(select(CreditTransaction).where(CreditTransaction.user_id == 88805))).scalars().all()) == 1


async def test_parallel_grants_only_credit_once(db, user_factory):
    import asyncio
    from app.database.session import create_session
    await user_factory(user_id=88806, credits='5')
    async def attempt():
        async with create_session() as session:
            granted = await grant(session, 88806)
            await session.commit()
            return granted
    results = await asyncio.gather(attempt(), attempt())
    assert sorted(results) == [False, True]
    async with create_session() as session:
        assert (await session.get(User, 88806)).credits == Decimal('3005')
        assert len((await session.execute(select(CreditTransaction).where(CreditTransaction.user_id == 88806))).scalars().all()) == 1


async def test_private_start_shows_honest_bonus_notice(session, user_factory, settings, monkeypatch):
    from types import SimpleNamespace
    from app.handlers import start
    user = await user_factory(user_id=88807)
    await grant(session, user.telegram_id)
    monkeypatch.setattr('app.services.group_accounts.link_private_account', AsyncMock())
    message = SimpleNamespace(chat=SimpleNamespace(type='private'), answer=AsyncMock())
    await start.cmd_start(message, session, user, settings, user_created=True)
    text = message.answer.await_args.args[0]
    assert '3000 NC' in text and 'не перевод Telegram Stars' in text
