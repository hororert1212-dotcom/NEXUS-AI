"""Основа учёта медиаопераций. Не отправляет запросы провайдерам.

Все функции работают в транзакции вызывающей стороны. Перед внешним запросом
обязательно зафиксировать dispatch; неоднозначные операции требуют проверки.
"""
from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_CEILING

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.ai.pricing import POLZA_MARGIN, POLZA_NC_PER_STAR, POLZA_NET_RUB_PER_STAR
from app.database.models import CreditTransaction, MediaBillingJob, TxKind, User
from app.services import credits

KINDS = frozenset({'image', 'video', 'music', 'sounds', 'model3d', 'tts', 'stt', 'audio'})
MAX_AMOUNT = Decimal('1000000000000')


def _amount(value: object, *, allow_zero: bool = False) -> Decimal:
    if isinstance(value, bool):
        raise ValueError('Некорректная сумма.')
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount > MAX_AMOUNT or (not allow_zero and amount == 0):
            raise ValueError
        if amount != amount.quantize(Decimal('0.001')):
            raise ValueError
        return amount
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError('Некорректная сумма.') from None


def rub_to_nc(cost_rub: object) -> Decimal:
    """Конвертация себестоимости Polza в NC по существующей формуле маржи."""
    if isinstance(cost_rub, bool):
        raise ValueError('Некорректная стоимость.')
    try:
        rub = Decimal(str(cost_rub))
        if not rub.is_finite() or rub < 0 or rub > Decimal('1000000'):
            raise ValueError
        result = (rub * POLZA_NC_PER_STAR / (POLZA_NET_RUB_PER_STAR * (Decimal('1') - POLZA_MARGIN)))
        return _amount(result.quantize(Decimal('0.001'), rounding=ROUND_CEILING), allow_zero=True)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError('Некорректная стоимость.') from None


async def reserve(session, *, job_id: str, user_id: int, kind: str, amount: Decimal) -> bool:
    """Создать резерв единожды. Коммитить только вместе с записью задания."""
    if not isinstance(job_id, str) or not re.fullmatch('[0-9a-f]{32}', job_id) or kind not in KINDS:
        raise ValueError('Некорректное задание.')
    amount = _amount(amount)
    dialect = session.get_bind().dialect.name
    insert = {'sqlite': sqlite_insert, 'postgresql': postgres_insert}.get(dialect)
    if insert is None:
        raise RuntimeError('Неизвестная БД для медиаопераций.')
    now = datetime.utcnow()
    added = (await session.execute(
        insert(MediaBillingJob).values(id=job_id, user_id=user_id, kind=kind, status='reserved',
                                       reserved_nc=amount, created_at=now, updated_at=now)
        .on_conflict_do_nothing(index_elements=['id']).returning(MediaBillingJob.id)
    )).scalar_one_or_none()
    if added is None:
        return False
    try:
        await credits.reserve(session, user_id, amount, reason=f'резерв медиа {job_id}')
    except BaseException:
        # Не допускаем фиксации задания без соответствующего списания.
        await session.rollback()
        raise
    return True


async def mark_dispatching(session, job_id: str) -> bool:
    """Фиксируется ДО отправки: после этого автоматический возврат запрещён."""
    result = await session.execute(update(MediaBillingJob)
        .where(MediaBillingJob.id == job_id, MediaBillingJob.status == 'reserved')
        .values(status='dispatching', updated_at=datetime.utcnow())
        .returning(MediaBillingJob.id).execution_options(synchronize_session=False))
    return result.scalar_one_or_none() is not None


async def mark_processing(session, job_id: str, provider_id: str) -> bool:
    if not isinstance(provider_id, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', provider_id):
        raise ValueError('Некорректный идентификатор операции провайдера.')
    result = await session.execute(update(MediaBillingJob)
        .where(MediaBillingJob.id == job_id, MediaBillingJob.status == 'dispatching')
        .values(status='processing', provider_id=provider_id, updated_at=datetime.utcnow())
        .returning(MediaBillingJob.id).execution_options(synchronize_session=False))
    return result.scalar_one_or_none() is not None


async def mark_review(session, job_id: str) -> bool:
    """Таймаут и неизвестный результат не означают отсутствия расходов."""
    result = await session.execute(update(MediaBillingJob)
        .where(MediaBillingJob.id == job_id, MediaBillingJob.status.in_(['dispatching', 'processing']))
        .values(status='review', updated_at=datetime.utcnow())
        .returning(MediaBillingJob.id).execution_options(synchronize_session=False))
    return result.scalar_one_or_none() is not None


async def _refund_atomic(session, user_id: int, amount: Decimal, job_id: str) -> None:
    if amount <= 0:
        return
    balance = (await session.execute(update(User).where(User.telegram_id == user_id)
        .values(credits=User.credits + amount).returning(User.credits)
        .execution_options(synchronize_session=False))).scalar_one()
    session.add(CreditTransaction(user_id=user_id, delta=amount, balance_after=balance,
                                  kind=TxKind.REFUND.value, reason=f'возврат медиа {job_id}',
                                  created_at=datetime.utcnow()))
    await session.flush()
    user = await session.get(User, user_id)
    if user is not None:
        await session.refresh(user, ['credits'])


async def cancel_before_dispatch(session, job_id: str) -> bool:
    """Вернуть резерв можно только до отметки отправки провайдеру."""
    row = (await session.execute(update(MediaBillingJob)
        .where(MediaBillingJob.id == job_id, MediaBillingJob.status == 'reserved')
        .values(status='cancelled', updated_at=datetime.utcnow())
        .returning(MediaBillingJob.user_id, MediaBillingJob.reserved_nc)
        .execution_options(synchronize_session=False))).one_or_none()
    if row is None:
        return False
    await _refund_atomic(session, row.user_id, Decimal(row.reserved_nc), job_id)
    return True


async def reconcile_unidentified_image_no_charge(session, *, job_id: str, user_id: int) -> bool:
    """Ручная сверка владельца: только review без ID Polza и известной стоимости.

    Вызывающая сторона обязана получить явное подтверждение отсутствия задания
    и расходов у провайдера. Возврат и отметка фиксируются одной транзакцией.
    """
    row = (await session.execute(update(MediaBillingJob)
        .where(MediaBillingJob.id == job_id, MediaBillingJob.user_id == user_id,
               MediaBillingJob.kind == 'image', MediaBillingJob.status == 'review',
               MediaBillingJob.provider_id.is_(None), MediaBillingJob.actual_nc.is_(None))
        .values(status='reconciled_zero', actual_nc=Decimal('0'), updated_at=datetime.utcnow())
        .returning(MediaBillingJob.user_id, MediaBillingJob.reserved_nc)
        .execution_options(synchronize_session=False))).one_or_none()
    if row is None:
        return False
    await _refund_atomic(session, row.user_id, Decimal(row.reserved_nc), job_id)
    return True


async def settle(session, job_id: str, actual_nc: Decimal) -> str:
    """Списать подтверждённую стоимость, либо сохранить резерв для проверки."""
    actual = _amount(actual_nc, allow_zero=True)
    row = (await session.execute(update(MediaBillingJob)
        .where(MediaBillingJob.id == job_id,
               MediaBillingJob.status.in_(['dispatching', 'processing']),
               MediaBillingJob.reserved_nc >= actual)
        .values(status='settled', actual_nc=actual, updated_at=datetime.utcnow())
        .returning(MediaBillingJob.user_id, MediaBillingJob.reserved_nc)
        .execution_options(synchronize_session=False))).one_or_none()
    if row is not None:
        await _refund_atomic(session, row.user_id, Decimal(row.reserved_nc) - actual, job_id)
        return 'settled'
    review = (await session.execute(update(MediaBillingJob)
        .where(MediaBillingJob.id == job_id,
               MediaBillingJob.status.in_(['dispatching', 'processing']),
               MediaBillingJob.reserved_nc < actual)
        .values(status='review', actual_nc=actual, updated_at=datetime.utcnow())
        .returning(MediaBillingJob.id).execution_options(synchronize_session=False))).scalar_one_or_none()
    return 'review' if review is not None else 'unchanged'
