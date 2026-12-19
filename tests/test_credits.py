"""Тесты AI-кредитов (п. 13–14 чек-листа)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.services import credits as credits_service


async def test_credit_accrual_and_balance(session, user_factory, settings):
    """Начисление и баланс."""
    user = await user_factory(user_id=1101, credits="0")
    await credits_service.accrue(
        session, user.telegram_id, Decimal("5000"), reason="тест"
    )
    await session.commit()
    assert await credits_service.balance(session, user.telegram_id) == Decimal("5000")

    txs = await credits_service.history(session, user.telegram_id)
    assert len(txs) == 1
    assert txs[0].kind == "accrual"
    assert txs[0].balance_after == Decimal("5000")


async def test_reserve_and_spend(session, user_factory, settings):
    """13. Списание AI-кредитов: резерв -> фактическое списание."""
    user = await user_factory(user_id=1102, credits="1000")
    reserved = await credits_service.reserve(
        session, user.telegram_id, Decimal("300"), reason="запрос"
    )
    await session.commit()
    assert reserved == Decimal("300")
    assert await credits_service.balance(session, user.telegram_id) == Decimal("700")

    # Фактический расход меньше резерва — возвращаем разницу
    spent = await credits_service.settle(
        session, user.telegram_id, Decimal("300"), Decimal("200")
    )
    await session.commit()
    assert spent == Decimal("200")
    assert await credits_service.balance(session, user.telegram_id) == Decimal("800")


async def test_insufficient_balance(session, user_factory, settings):
    """14. Недостаточный баланс — отказ без ухода в минус."""
    user = await user_factory(user_id=1103, credits="100")
    with pytest.raises(credits_service.InsufficientCredits) as exc:
        await credits_service.reserve(session, user.telegram_id, Decimal("500"))
    assert exc.value.balance == Decimal("100")
    assert await credits_service.balance(session, user.telegram_id) == Decimal("100")

    # Прямое списание тоже не уходит в минус
    with pytest.raises(credits_service.InsufficientCredits):
        await credits_service.charge(session, user.telegram_id, Decimal("500"), reason="x")
    await session.rollback()
    assert await credits_service.balance(session, user.telegram_id) == Decimal("100")


async def test_refund_restores_balance(session, user_factory, settings):
    """Возврат резерва при ошибке провайдера."""
    user = await user_factory(user_id=1104, credits="1000")
    await credits_service.reserve(session, user.telegram_id, Decimal("400"))
    await session.commit()
    await credits_service.refund(session, user.telegram_id, Decimal("400"), "ошибка")
    await session.commit()
    assert await credits_service.balance(session, user.telegram_id) == Decimal("1000")


async def test_settle_never_goes_negative(session, user_factory, settings):
    """Фактическое списание выше резерва не создаёт отрицательный баланс."""
    user = await user_factory(user_id=1105, credits="100")
    await credits_service.reserve(session, user.telegram_id, Decimal("100"))
    await session.commit()
    # Фактически списалось больше, чем зарезервировано
    spent = await credits_service.settle(
        session, user.telegram_id, Decimal("100"), Decimal("999")
    )
    await session.commit()
    assert await credits_service.balance(session, user.telegram_id) >= Decimal("0")
    assert spent <= Decimal("100")


def test_estimate_credits_math(settings):
    """Точность расчёта NC без ошибок float: 1000 NC = 0.01 USD."""
    # 1000 токенов входа при $1 за 1М = $0.001 = 100 NC
    cost = credits_service.estimate_credits(
        tokens_in=1000, tokens_out=0,
        price_in=Decimal("1"), price_out=Decimal("0"),
    )
    assert cost == Decimal("100.000")

    # Бесплатная модель —0
    free = credits_service.estimate_credits(
        tokens_in=1000, tokens_out=1000,
        price_in=Decimal("0"), price_out=Decimal("0"),
    )
    assert free == Decimal("0")


async def test_owner_reserve_is_unlimited(session, user_factory, settings):
    """OWNER unlimited: резерв не расходует кредиты и не падает при 0 NC.

    Спецификация: план OWNER без ограничений — раньше владелец с 0 NC
    получал «Недостаточно AI-кредитов» на платной модели (баг).
    """
    owner = await user_factory(user_id=settings.owner_id, credits="0")

    got = await credits_service.reserve(
        session, owner.telegram_id, Decimal("123.45"), reason="тест"
    )

    assert got == Decimal("0")  # ничего не зарезервировано
    assert await credits_service.balance(session, owner.telegram_id) == Decimal("0")


async def test_non_owner_still_blocked_without_credits(session, user_factory):
    """Контроль: обычный пользователь без NC по-прежнему получает отказ."""
    user = await user_factory(user_id=771, credits="0")
    with pytest.raises(credits_service.InsufficientCredits):
        await credits_service.reserve(session, user.telegram_id, Decimal("10"))
