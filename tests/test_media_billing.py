"""Резервы будущих медиаопераций: реальные транзакции SQLite, без API."""
import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.database.models import CreditTransaction, MediaBillingJob, User
from app.database.session import create_session
from app.services import credits, media_billing as billing


async def test_reserve_dispatch_settle_is_idempotent(session, user_factory):
    user = await user_factory(user_id=94501, credits='100')
    job_id = 'a' * 32
    assert await billing.reserve(session, job_id=job_id, user_id=user.telegram_id, kind='image', amount=Decimal('20'))
    assert not await billing.reserve(session, job_id=job_id, user_id=user.telegram_id, kind='image', amount=Decimal('20'))
    await session.commit()
    assert user.credits == Decimal('80')
    assert await billing.mark_dispatching(session, job_id)
    assert not await billing.mark_dispatching(session, job_id)
    assert not await billing.cancel_before_dispatch(session, job_id)
    assert await billing.mark_processing(session, job_id, 'gen_123')
    assert await billing.settle(session, job_id, Decimal('7.125')) == 'settled'
    assert await billing.settle(session, job_id, Decimal('7.125')) == 'unchanged'
    await session.commit()
    await session.refresh(user)
    job = await session.get(MediaBillingJob, job_id, populate_existing=True)
    assert job.status == 'settled' and job.actual_nc == Decimal('7.125')
    assert user.credits == Decimal('92.875')
    rows = (await session.execute(select(CreditTransaction).where(CreditTransaction.user_id == user.telegram_id))).scalars().all()
    assert [row.delta for row in rows] == [Decimal('-20'), Decimal('12.875')]


async def test_timeout_and_unknown_cost_hold_reserve(session, user_factory):
    user = await user_factory(user_id=94502, credits='100')
    job_id = 'b' * 32
    await billing.reserve(session, job_id=job_id, user_id=user.telegram_id, kind='video', amount=Decimal('40'))
    await billing.mark_dispatching(session, job_id)
    assert await billing.mark_review(session, job_id)
    assert not await billing.cancel_before_dispatch(session, job_id)
    assert await billing.settle(session, job_id, Decimal('1')) == 'unchanged'
    await session.commit()
    await session.refresh(user)
    assert user.credits == Decimal('60')
    assert (await session.get(MediaBillingJob, job_id)).status == 'review'


async def test_more_than_reserved_held_for_review(session, user_factory):
    user = await user_factory(user_id=94503, credits='100')
    job_id = 'c' * 32
    await billing.reserve(session, job_id=job_id, user_id=user.telegram_id, kind='music', amount=Decimal('10'))
    await billing.mark_dispatching(session, job_id)
    assert await billing.settle(session, job_id, Decimal('50')) == 'review'
    await session.commit()
    await session.refresh(user)
    job = await session.get(MediaBillingJob, job_id, populate_existing=True)
    assert user.credits == Decimal('90') and job.actual_nc == 50 and job.status == 'review'


async def test_cancel_only_before_dispatch(session, user_factory):
    user = await user_factory(user_id=94504, credits='100')
    job_id = 'd' * 32
    await billing.reserve(session, job_id=job_id, user_id=user.telegram_id, kind='tts', amount=Decimal('5'))
    assert await billing.cancel_before_dispatch(session, job_id)
    assert not await billing.cancel_before_dispatch(session, job_id)
    assert not await billing.mark_dispatching(session, job_id)
    await session.commit()
    await session.refresh(user)
    assert user.credits == 100


async def test_insufficient_credits_rolls_back_job(session, user_factory):
    user = await user_factory(user_id=94505, credits='1')
    with pytest.raises(credits.InsufficientCredits):
        await billing.reserve(session, job_id='e' * 32, user_id=user.telegram_id, kind='image', amount=Decimal('50'))
    await session.commit()
    assert await session.get(MediaBillingJob, 'e' * 32) is None
    await session.refresh(user)
    assert user.credits == 1


@pytest.mark.parametrize('value', ['NaN', 'Infinity', '-1', '0.0001', True, '1000000000001'])
def test_invalid_actual_values_rejected(value):
    with pytest.raises(ValueError):
        billing._amount(value, allow_zero=True)


def test_polza_rub_to_nc_uses_existing_margin_and_rounds_up():
    assert billing.rub_to_nc(Decimal('1.66')) == Decimal('3750.000')
    assert billing.rub_to_nc('0.000001') == Decimal('0.003')
    with pytest.raises(ValueError):
        billing.rub_to_nc('NaN')


async def test_parallel_settlement_refunds_only_once(db, user_factory):
    user = await user_factory(user_id=94506, credits='100')
    job_id = 'f' * 32
    async with create_session() as session:
        await billing.reserve(session, job_id=job_id, user_id=user.telegram_id, kind='stt', amount=Decimal('40'))
        await billing.mark_dispatching(session, job_id)
        await session.commit()
    async def settle_once():
        async with create_session() as session:
            result = await billing.settle(session, job_id, Decimal('10'))
            await session.commit()
            return result
    assert sorted(await asyncio.gather(settle_once(), settle_once())) == ['settled', 'unchanged']
    async with create_session() as session:
        assert (await session.get(User, user.telegram_id)).credits == 90
        txs = (await session.execute(select(CreditTransaction).where(CreditTransaction.user_id == user.telegram_id))).scalars().all()
        assert len(txs) == 2


async def test_reserve_rolls_back_with_outer_transaction(session, user_factory):
    user = await user_factory(user_id=94507, credits='100')
    await session.commit()
    await billing.reserve(session, job_id='1' * 32, user_id=user.telegram_id, kind='image', amount=Decimal('20'))
    await session.rollback()
    assert await session.get(MediaBillingJob, '1' * 32) is None
    await session.refresh(user)
    assert user.credits == 100


async def test_parallel_reservations_cannot_overdraw(db, user_factory):
    user = await user_factory(user_id=94508, credits='100')

    async def reserve_once(job_id):
        async with create_session() as session:
            try:
                await billing.reserve(session, job_id=job_id, user_id=user.telegram_id,
                                      kind='image', amount=Decimal('70'))
                await session.commit()
                return 'reserved'
            except credits.InsufficientCredits:
                return 'insufficient'

    assert sorted(await asyncio.gather(reserve_once('2' * 32), reserve_once('3' * 32))) == ['insufficient', 'reserved']
    async with create_session() as session:
        assert (await session.get(User, user.telegram_id)).credits == 30
        jobs = (await session.execute(select(MediaBillingJob).where(MediaBillingJob.user_id == user.telegram_id))).scalars().all()
        assert len(jobs) == 1 and jobs[0].status == 'reserved'


async def test_parallel_cancellation_refunds_only_once(db, user_factory):
    user = await user_factory(user_id=94509, credits='100')
    job_id = '4' * 32
    async with create_session() as session:
        await billing.reserve(session, job_id=job_id, user_id=user.telegram_id,
                              kind='audio', amount=Decimal('40'))
        await session.commit()

    async def cancel_once():
        async with create_session() as session:
            result = await billing.cancel_before_dispatch(session, job_id)
            await session.commit()
            return result

    assert sorted(await asyncio.gather(cancel_once(), cancel_once())) == [False, True]
    async with create_session() as session:
        assert (await session.get(User, user.telegram_id)).credits == 100
        txs = (await session.execute(select(CreditTransaction).where(CreditTransaction.user_id == user.telegram_id))).scalars().all()
        assert len(txs) == 2


def test_media_migration_upgrade_and_downgrade(tmp_path):
    import os
    import sqlite3
    import subprocess
    import sys

    path = tmp_path / 'migration.db'
    env = dict(os.environ, DATABASE_URL=f'sqlite+aiosqlite:///{path}')
    def migrate(*args):
        subprocess.run([sys.executable, '-m', 'alembic', *args], env=env,
                       check=True, capture_output=True, text=True, timeout=30)
    def has_table():
        with sqlite3.connect(path) as connection:
            return connection.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='media_billing_jobs'").fetchone()[0] == 1
    migrate('upgrade', 'd72b6197c124')
    assert not has_table()
    migrate('upgrade', 'head')
    assert has_table()
    migrate('downgrade', 'd72b6197c124')
    assert not has_table()
    migrate('upgrade', 'head')
    assert has_table()


async def test_manual_reconciliation_refunds_only_unidentified_review_once(session, user_factory):
    user = await user_factory(user_id=94600, credits='100')
    uid = user.telegram_id
    for job_id in ('a' * 32, 'b' * 32, 'c' * 32):
        await billing.reserve(session, job_id=job_id, user_id=uid, kind='image', amount=Decimal('20'))
        await billing.mark_dispatching(session, job_id)
    await billing.mark_review(session, 'a' * 32)
    await billing.mark_processing(session, 'b' * 32, 'gen_123')
    await billing.mark_review(session, 'b' * 32)
    await billing.settle(session, 'c' * 32, Decimal('5'))
    await session.commit()
    assert not await billing.reconcile_unidentified_image_no_charge(session, job_id='a' * 32, user_id=uid+1)
    assert not await billing.reconcile_unidentified_image_no_charge(session, job_id='b' * 32, user_id=uid)
    assert not await billing.reconcile_unidentified_image_no_charge(session, job_id='c' * 32, user_id=uid)
    assert await billing.reconcile_unidentified_image_no_charge(session, job_id='a' * 32, user_id=uid)
    assert not await billing.reconcile_unidentified_image_no_charge(session, job_id='a' * 32, user_id=uid)
    await session.commit()
    await session.refresh(user)
    assert user.credits == Decimal('75')
    job = await session.get(MediaBillingJob, 'a' * 32, populate_existing=True)
    assert job.status == 'reconciled_zero' and job.actual_nc == 0
    assert (await session.get(MediaBillingJob, 'c' * 32, populate_existing=True)).actual_nc == 5


async def test_manual_reconciliation_concurrent_refunds_once(db, user_factory):
    user = await user_factory(user_id=94601, credits='100')
    uid = user.telegram_id
    job_id = '9' * 32
    async with create_session() as session:
        await billing.reserve(session, job_id=job_id, user_id=uid, kind='image', amount=Decimal('20'))
        await billing.mark_dispatching(session, job_id)
        await billing.mark_review(session, job_id)
        await session.commit()
    async def reconcile():
        async with create_session() as session:
            result = await billing.reconcile_unidentified_image_no_charge(session, job_id=job_id, user_id=uid)
            await session.commit()
            return result
    assert sorted(await asyncio.gather(reconcile(), reconcile())) == [False, True]
    async with create_session() as session:
        assert (await session.get(User, uid)).credits == 100
        txs = (await session.execute(select(CreditTransaction).where(CreditTransaction.user_id == uid))).scalars().all()
        assert len(txs) == 2
