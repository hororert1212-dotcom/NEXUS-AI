"""Независимые пользователи могут обращаться к модели одновременно."""
import asyncio
from decimal import Decimal

from app.ai import registry
from app.ai.providers.base import ChatResult, Usage
from app.database.models import User
from app.database.session import create_session
from app.handlers import groups
from app.services import chat_service


def test_group_locks_do_not_collide():
    first = groups._group_lock(-1, 1000)
    assert first is groups._group_lock(-2, 1000)
    assert first is not groups._group_lock(-1, 1128)


async def test_independent_users_reach_provider_concurrently(db, user_factory, settings, monkeypatch):
    first = await user_factory(user_id=9301, plan="pro", credits="1000")
    second = await user_factory(user_id=9429, plan="pro", credits="1000")
    both_entered = asyncio.Event()
    release = asyncio.Event()

    class SlowProvider:
        entered = 0

        async def chat(self, model, messages, **kwargs):
            self.entered += 1
            if self.entered == 2:
                both_entered.set()
            await asyncio.wait_for(release.wait(), timeout=10)
            return ChatResult(text="Готово", usage=Usage(tokens_in=20, tokens_out=10), latency_ms=1)

    provider = SlowProvider()
    monkeypatch.setattr(registry, "get_adapter", lambda *args: provider)

    async def request(user_id):
        async with create_session() as session:
            user = await session.get(User, user_id)
            return await chat_service.handle_text(session, user, settings, "Отдельный вопрос")

    tasks = [asyncio.create_task(request(first.telegram_id)), asyncio.create_task(request(second.telegram_id))]
    try:
        await asyncio.wait_for(both_entered.wait(), timeout=10)
        assert not any(task.done() for task in tasks)
    finally:
        release.set()
    outcomes = await asyncio.gather(*tasks)
    assert all(outcome.ok for outcome in outcomes)
    async with create_session() as session:
        for user_id in (first.telegram_id, second.telegram_id):
            user = await session.get(User, user_id)
            assert Decimal(user.credits) < Decimal("1000")


async def test_group_users_parallel_even_if_old_lock_hash_collided(db, user_factory, settings, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from sqlalchemy import select
    from app.database.models import GroupSettings, RequestStat
    from app.services.group_accounts import link_private_account

    owner = await user_factory(user_id=settings.owner_id, credits="1000")
    first = await user_factory(user_id=9301, plan="pro", credits="1000")
    second = await user_factory(user_id=9429, plan="pro", credits="1000")
    async with create_session() as session:
        await link_private_account(session, first.telegram_id)
        await link_private_account(session, second.telegram_id)
        session.add(GroupSettings(chat_id=-4000, response_mode="mention", payer_mode="owner"))
        await session.commit()

    entered = asyncio.Event()
    release = asyncio.Event()

    class SlowProvider:
        count = 0
        async def chat(self, model, messages, **kwargs):
            self.count += 1
            if self.count == 2:
                entered.set()
            await asyncio.wait_for(release.wait(), timeout=10)
            return ChatResult(text="Ответ", usage=Usage(tokens_in=20, tokens_out=10), latency_ms=1)

    fake = SlowProvider()
    monkeypatch.setattr(registry, "get_adapter", lambda *args: fake)

    async def request(user_id):
        status = SimpleNamespace(edit_text=AsyncMock())
        message = SimpleNamespace(chat=SimpleNamespace(id=-4000), from_user=SimpleNamespace(id=user_id, is_bot=False),
            sender_chat=None, text="/ai вопрос", reply_to_message=None,
            bot=SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(id=999, username="TestBot"))),
            answer=AsyncMock(return_value=status))
        async with create_session() as session:
            user = await session.get(User, user_id)
            await groups.group_message(message, session, user, settings)
        return message

    tasks = [asyncio.create_task(request(first.telegram_id)), asyncio.create_task(request(second.telegram_id))]
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)
        assert not any(task.done() for task in tasks)
    finally:
        release.set()
    await asyncio.gather(*tasks)
    async with create_session() as session:
        payer = await session.get(User, owner.telegram_id)
        assert payer.credits < Decimal("1000")
        for user_id in (first.telegram_id, second.telegram_id):
            assert (await session.get(User, user_id)).credits == Decimal("1000")
        stats = (await session.execute(select(RequestStat).where(RequestStat.kind == "group_chat"))).scalars().all()
        assert len(stats) == 2 and all(stat.credits > 0 for stat in stats)


def test_windows_parallel_configuration_is_explicit_and_does_not_kill_ollama():
    from pathlib import Path
    script = Path("scripts/configure-ollama-parallel.ps1").read_text(encoding="utf-8-sig")
    assert "OLLAMA_NUM_PARALLEL" in script
    assert "SetEnvironmentVariable('OLLAMA_NUM_PARALLEL', $choice, 'User')" in script
    assert "Read-Host" in script
    assert "Stop-Process" not in script and "taskkill" not in script.lower()
    assert Path("scripts/configure-ollama-parallel.ps1").read_bytes().startswith(b"\xef\xbb\xbf")
