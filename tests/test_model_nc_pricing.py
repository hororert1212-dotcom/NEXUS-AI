"""Списание NC за модели и корректность оценки использования."""
import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from app.ai import pricing
from app.ai.providers.base import ChatResult, Usage, ProviderError, ProviderErrorKind
from app.database.models import AIModel
from app.services import chat_service, credits, settings_service


async def test_free_model_charges_and_owner_too(session, user_factory, settings, fake_provider):
    owner = await user_factory(user_id=settings.owner_id, credits="1000")
    outcome = await chat_service.handle_text(session, owner, settings, "Привет")
    assert outcome.ok
    assert outcome.credits_spent == Decimal("1.500")
    await session.refresh(owner)
    assert owner.credits == Decimal("998.500")


async def test_zero_balance_blocks_free_model(session, user_factory, settings, fake_provider):
    user = await user_factory(user_id=811, credits="0")
    outcome = await chat_service.handle_text(session, user, settings, "Привет")
    assert outcome.error_kind == "insufficient_credits"
    assert fake_provider.calls == []


async def test_no_usage_estimates_and_charges(session, user_factory, settings, fake_provider, monkeypatch):
    async def no_usage(*args, **kwargs):
        return ChatResult(text="Ответ тест", usage=Usage())
    monkeypatch.setattr(fake_provider, "chat", no_usage)
    user = await user_factory(user_id=812, credits="1000")
    result = await chat_service.handle_text(session, user, settings, "Как дела?")
    assert result.ok and result.credits_spent > 0 and result.tokens_in > 0 and result.tokens_out > 0


async def test_model_rate_overrides_paid_and_free(session, settings):
    model = (await session.execute(select(AIModel).limit(1))).scalars().first()
    model.is_free = True
    model.price_in = Decimal("0")
    model.price_out = Decimal("0")
    assert await pricing.model_credit_rate(session, model) == Decimal(10)
    await settings_service.set_value(session, f"model_nc_rate:{model.id}", "25")
    rate = await pricing.model_credit_rate(session, model)
    usd, nc = pricing.charge_for_model(model, 1000, 1000, 500, rate, settings)
    assert nc == Decimal("50") and usd == 0  # reasoning уже включён в output


async def test_failure_returns_nc(session, user_factory, settings, fake_provider_factory):
    fake_provider_factory(fail_with=ProviderError(ProviderErrorKind.TIMEOUT, "timeout"))
    user = await user_factory(user_id=813, credits="1000")
    result = await chat_service.handle_text(session, user, settings, "Тест")
    await session.refresh(user)
    assert result.error_kind == "timeout" and user.credits == Decimal("1000")


async def test_concurrent_reserves_no_overspend(db, user_factory):
    from app.database.session import create_session
    await user_factory(user_id=814, credits="10")
    async def attempt():
        async with create_session() as s:
            try:
                await credits.reserve(s, 814, Decimal("7"))
                await s.commit()
                return True
            except credits.InsufficientCredits:
                await s.rollback()
                return False
    assert sorted(await asyncio.gather(attempt(), attempt())) == [False, True]


def test_buy_nc_button_is_on_main_menu(settings):
    from app.keyboards.main_menu import main_menu
    kb = main_menu(SimpleNamespace(telegram_id=811, role="user"), settings)
    assert "s:buy_credits" in [b.callback_data for row in kb.inline_keyboard for b in row]


async def test_admin_changes_model_rate(session, user_factory, settings):
    from app.admin.providers import on_model_nc_rate
    model = (await session.execute(select(AIModel).limit(1))).scalars().first()
    admin = await user_factory(user_id=settings.owner_id, credits="0")
    state = SimpleNamespace(get_data=AsyncMock(return_value={"nc_model_id": model.id}), clear=AsyncMock())
    message = SimpleNamespace(text="17.5", answer=AsyncMock())
    await on_model_nc_rate(message, session, admin, settings, state)
    assert await pricing.model_credit_rate(session, model) == Decimal("17.5")
    state.clear.assert_awaited_once()


async def test_usage_estimate_noted(session, user_factory, settings, fake_provider, monkeypatch):
    async def no_usage(*args, **kwargs):
        return ChatResult(text="Тест", usage=Usage())
    monkeypatch.setattr(fake_provider, "chat", no_usage)
    user = await user_factory(user_id=815, credits="1000")
    outcome = await chat_service.handle_text(session, user, settings, "Привет")
    assert outcome.ok and outcome.warnings
