"""Админ останавливает только запросы своей группы, без потери резервов."""
import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.ai import registry
from app.ai.providers.base import ChatResult, Usage
from app.database.models import RequestStat, User
from app.database.session import create_session
from app.handlers import group_duel, groups
from app.services import group_requests
from app.services.group_accounts import link_private_account
from test_group_duel import make_state, configure_state, make_message


def group_message(user_id, chat_id):
    status = SimpleNamespace(edit_text=AsyncMock())
    return SimpleNamespace(chat=SimpleNamespace(id=chat_id, type="group"),
        from_user=SimpleNamespace(id=user_id, is_bot=False), sender_chat=None, text="/ai вопрос",
        reply_to_message=None, bot=SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(id=999, username="TestBot"))),
        answer=AsyncMock(return_value=status))


async def test_cancel_all_group_chat_duel_and_waiter_isolated_from_other_group(session, user_factory, settings, monkeypatch):
    first = await user_factory(user_id=9201, plan="pro", credits="1000")
    second = await user_factory(user_id=9202, plan="pro", credits="1000")
    outsider = await user_factory(user_id=9203, plan="pro", credits="1000")
    admin = await user_factory(user_id=settings.owner_id, credits="1000")
    for user in (first, second, outsider):
        await link_private_account(session, user.telegram_id)
    choices = await group_duel._available_models(session, second, settings)
    state = make_state(second.telegram_id, chat_id=-5100)
    await configure_state(state, *choices[:2], turns=2)
    await session.commit()
    entered = asyncio.Event()
    release_other = asyncio.Event()
    cancelled = []
    class Provider:
        calls = 0
        async def chat(self, model, messages, **kwargs):
            self.calls += 1
            call = self.calls
            if call >= 3:
                entered.set()
            try:
                await release_other.wait()
            except asyncio.CancelledError:
                cancelled.append(call)
                raise
            return ChatResult(text="Ответ", usage=Usage(tokens_in=20, tokens_out=10), latency_ms=1)
    provider = Provider()
    monkeypatch.setattr(registry, "get_adapter", lambda *args: provider)

    async def chat(user_id, chat_id):
        async with create_session() as s:
            user = await s.get(User, user_id)
            await groups.group_message(group_message(user_id, chat_id), s, user, settings)

    async def duel():
        async with create_session() as s:
            user = await s.get(User, second.telegram_id)
            callback = SimpleNamespace(data="duel:abc123:go", message=make_message(), answer=AsyncMock())
            await group_duel.duel_action(callback, state, s, user, settings)

    jobs = [asyncio.create_task(chat(first.telegram_id, -5100)),
            asyncio.create_task(duel()), asyncio.create_task(chat(outsider.telegram_id, -5200))]
    try:
        await asyncio.wait_for(entered.wait(), 10)
        # Второе сообщение того же участника уже ждёт пользовательский lock.
        waiter = asyncio.create_task(chat(first.telegram_id, -5100))
        jobs.append(waiter)
        for _ in range(100):
            if len(group_requests._active.get(-5100, ())) == 3:
                break
            await asyncio.sleep(0.01)
        assert len(group_requests._active.get(-5100, ())) == 3
        unauthorized = SimpleNamespace(data="g:stop_all:run", message=SimpleNamespace(chat=SimpleNamespace(id=-5100), edit_text=AsyncMock()),
            bot=SimpleNamespace(get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member"))), answer=AsyncMock())
        await groups.stop_all_callback(unauthorized, first, settings)
        assert "администратор" in unauthorized.answer.await_args.args[0] and not cancelled
        authorized = SimpleNamespace(data="g:stop_all:run", message=SimpleNamespace(chat=SimpleNamespace(id=-5100), edit_text=AsyncMock()),
            bot=unauthorized.bot, answer=AsyncMock())
        await groups.stop_all_callback(authorized, admin, settings)
        assert "3" in authorized.answer.await_args.args[0]
        await asyncio.wait_for(asyncio.gather(jobs[0], jobs[1], waiter), 5)
        assert len(cancelled) == 2 and provider.calls == 3
        assert not jobs[2].done()  # другая группа не остановлена
        release_other.set()
        await asyncio.wait_for(jobs[2], 5)
    finally:
        release_other.set()
        for job in jobs:
            if not job.done():
                job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
    async with create_session() as s:
        for user_id in (first.telegram_id, second.telegram_id):
            assert (await s.get(User, user_id)).credits == Decimal("1000")
        assert (await s.get(User, outsider.telegram_id)).credits < Decimal("1000")
        stats = (await s.execute(select(RequestStat))).scalars().all()
        assert len(stats) == 3 and sorted(r.status for r in stats) == ["error", "error", "ok"]
    assert not group_requests._active


async def test_stop_command_requires_group_admin(session, user_factory, settings):
    user = await user_factory(user_id=9210)
    message = group_message(user.telegram_id, -5101)
    message.text = "/ai_stop_all"
    message.bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member"))
    with group_requests.track(-5101) as event:
        await groups.group_message(message, session, user, settings)
        assert not event.is_set() and "администратор" in message.answer.await_args.args[0]
        message.bot.get_chat_member.return_value.status = "administrator"
        await groups.group_message(message, session, user, settings)
        assert event.is_set() and "1" in message.answer.await_args.args[0]
