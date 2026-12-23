"""Диалог двух моделей: без настоящих запросов к Telegram или Ollama."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import select

from app.database.models import DialogMessage, GroupAccountLink, GroupSettings, RequestStat
from app.handlers import group_duel
from app.services.group_accounts import link_private_account


def make_state(user_id, chat_id=-5100):
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=123, chat_id=chat_id, user_id=user_id))


async def configure_state(state, first, second, *, mode="sender", turns=2, topic="Тема"):
    await state.set_state(group_duel.DuelStates.setup)
    await state.update_data(token="abc123", turns=turns, topic=topic, model_a=first.id, model_b=second.id,
                            confirmed_payer_mode=mode, confirmed_a=first.id, confirmed_b=second.id,
                            confirmed_turns=turns, confirmed_topic=topic, confirmed_memory=True, confirmed_length="standard")


def make_message():
    status = SimpleNamespace(edit_text=AsyncMock())
    return SimpleNamespace(chat=SimpleNamespace(id=-5100, type="group"), answer=AsyncMock(return_value=status))


async def test_two_models_dialogue_billed_per_turn_without_private_history(session, user_factory, settings, fake_provider):
    owner = await user_factory(user_id=settings.owner_id, credits="1000")
    from app.services.settings_service import set_value
    await set_value(session, f'display_currency:{owner.telegram_id}', 'STAR')
    await link_private_account(session, owner.telegram_id)
    choices = await group_duel._available_models(session, owner, settings)
    assert len(choices) >= 2
    first, second = choices[:2]
    state = make_state(owner.telegram_id)
    await configure_state(state, first, second)
    await session.commit()
    message = make_message()
    await group_duel._run_dialogue(message, session, state, owner, settings, "abc123")
    assert [call[0] for call in fake_provider.calls] == [first.slug, second.slug]
    assert any("тестовый ответ" in m.content for m in fake_provider.calls[1][1] if isinstance(m.content, str))
    assert (await session.execute(select(DialogMessage))).scalars().all() == []
    stats = (await session.execute(select(RequestStat).where(RequestStat.kind == "group_duel"))).scalars().all()
    assert len(stats) == 2 and all(row.credits > 0 for row in stats)
    await session.refresh(owner)
    assert Decimal(owner.credits) == Decimal("1000") - sum(row.credits for row in stats)
    assert owner.active_dialog_id is None
    assert "2/2" in message.answer.await_args.args[0]
    calls = [call.args[0] for call in message.answer.await_args_list]
    assert len(calls) == 4  # запуск, два ответа с подписью, единый итог
    assert calls[1].startswith(f"🤖 {first.display_name}\n\n")
    assert calls[2].startswith(f"🤖 {second.display_name}\n\n")
    summary = calls[-1]
    assert first.display_name in summary and second.display_name in summary
    assert "1. " in summary and "2. " in summary and "Общее время" in summary
    assert f"{sum(row.credits for row in stats):g} NC" in summary
    assert summary.count('⭐') == 3  # две реплики и итог в валюте автора
    assert not any(text.startswith(("💳", "🗣 Реплика", "✅ Запрос завершён")) for text in calls)
    assert await state.get_state() is None


async def test_changed_settings_require_new_confirmation(session, user_factory, settings, fake_provider):
    owner = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, owner.telegram_id)
    choices = await group_duel._available_models(session, owner, settings)
    state = make_state(owner.telegram_id)
    await configure_state(state, *choices[:2])
    await state.update_data(turns=6)  # изменили после подтверждения двух реплик
    await session.commit()
    message = make_message()
    await group_duel._run_dialogue(message, session, state, owner, settings, "abc123")
    assert not fake_provider.calls
    assert "подтвердите" in message.answer.await_args.args[0].lower()


async def test_other_user_cannot_launch_owner_sponsored_dialogue(session, user_factory, settings, fake_provider):
    owner = await user_factory(user_id=settings.owner_id, credits="1000")
    user = await user_factory(user_id=8202, plan="pro", credits="1000")
    await link_private_account(session, user.telegram_id)
    session.add(GroupSettings(chat_id=-5100, response_mode="mention", payer_mode="owner"))
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    await configure_state(state, *choices[:2], mode="owner")
    await session.commit()
    message = make_message()
    await group_duel._run_dialogue(message, session, state, user, settings, "abc123")
    assert not fake_provider.calls
    await session.refresh(owner)
    assert Decimal(owner.credits) == Decimal("1000")


async def test_unlinked_user_cannot_run_dialogue(session, user_factory, settings, fake_provider):
    user = await user_factory(user_id=8203, plan="pro", credits="1000")
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    await configure_state(state, *choices[:2])
    message = make_message()
    await group_duel._run_dialogue(message, session, state, user, settings, "abc123")
    assert not fake_provider.calls
    assert await session.get(GroupAccountLink, user.telegram_id) is None


async def test_stop_between_turns(session, user_factory, settings, monkeypatch):
    from app.ai import registry
    from app.ai.providers.base import ChatResult, Usage

    user = await user_factory(user_id=8204, plan="pro", credits="1000")
    await link_private_account(session, user.telegram_id)
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    await configure_state(state, *choices[:2])
    class FakeProvider:
        calls = 0
        async def chat(self, model, messages, **kwargs):
            self.calls += 1
            await state.update_data(cancel_requested=True)
            return ChatResult(text="Реплика", usage=Usage(tokens_in=10, tokens_out=10), latency_ms=5)
    provider = FakeProvider()
    monkeypatch.setattr(registry, "get_adapter", lambda *args: provider)
    await session.commit()
    message = make_message()
    await group_duel._run_dialogue(message, session, state, user, settings, "abc123")
    assert provider.calls == 1
    assert "1/2" in message.answer.await_args.args[0]


async def test_menu_selection_confirmation_and_launch(session, user_factory, settings, fake_provider):
    user = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, user.telegram_id)
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    message = make_message()
    message.answer.return_value.message_id = 12345
    await group_duel._begin(message, session, user, state)
    token = (await state.get_data())["token"]

    async def action(value):
        cb = SimpleNamespace(data=f"duel:{token}:{value}", message=message, answer=AsyncMock())
        await group_duel.duel_action(cb, state, session, user, settings)
        return cb

    await action(f"picka:{choices[0].id}")
    await action(f"pickb:{choices[1].id}")
    await state.update_data(turns=2)
    await action("topic")
    reply = SimpleNamespace(chat=message.chat, text="Обсудите Python", reply_to_message=SimpleNamespace(message_id=12345), answer=message.answer)
    await group_duel.receive_topic(reply, state, session, user)
    assert (await state.get_data())["topic"] == "Обсудите Python"
    await action("review")
    assert (await state.get_data())["confirmed_turns"] == 2
    await action("go")
    assert len(fake_provider.calls) == 2
    assert await state.get_state() is None


async def test_another_user_cannot_use_wizard(session, user_factory, settings):
    user = await user_factory(user_id=8207)
    state = make_state(user.telegram_id)
    cb = SimpleNamespace(data="duel:someoneelses:go", message=make_message(), answer=AsyncMock())
    await group_duel.duel_action(cb, state, session, user, settings)
    assert "другому" in cb.answer.await_args.args[0]


async def test_provider_failure_stops_and_only_successful_turn_charged(session, user_factory, settings, monkeypatch):
    from app.ai import registry
    from app.ai.providers.base import ChatResult, Usage, ProviderError, ProviderErrorKind

    user = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, user.telegram_id)
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    await configure_state(state, *choices[:2])
    class FakeProvider:
        calls = 0
        async def chat(self, model, messages, **kwargs):
            self.calls += 1
            if self.calls == 2:
                raise ProviderError(ProviderErrorKind.UNAVAILABLE, "offline")
            return ChatResult(text="Реплика", usage=Usage(tokens_in=20, tokens_out=10), latency_ms=5)
    provider = FakeProvider()
    monkeypatch.setattr(registry, "get_adapter", lambda *args: provider)
    await session.commit()
    message = make_message()
    await group_duel._run_dialogue(message, session, state, user, settings, "abc123")
    stats = (await session.execute(select(RequestStat).where(RequestStat.kind == "group_duel").order_by(RequestStat.id))).scalars().all()
    assert [row.status for row in stats] == ["ok", "error"]
    await session.refresh(user)
    assert Decimal(user.credits) == Decimal("1000") - stats[0].credits
    assert "1/2" in message.answer.await_args.args[0]
    assert "Причина остановки" in message.answer.await_args.args[0]
    assert "не завершена" in message.answer.await_args.args[0]
    assert not any((call.args[0] if call.args else "").startswith("💳") for call in message.answer.await_args_list)


async def test_double_click_cannot_launch_twice(session, user_factory, settings, monkeypatch):
    import asyncio
    from app.ai import registry
    from app.ai.providers.base import ChatResult, Usage
    from app.database.session import create_session

    user = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, user.telegram_id)
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    await configure_state(state, *choices[:2])
    await session.commit()
    class SlowProvider:
        calls = 0
        async def chat(self, model, messages, **kwargs):
            self.calls += 1
            await asyncio.sleep(0.03)
            return ChatResult(text="Реплика", usage=Usage(tokens_in=10, tokens_out=10), latency_ms=30)
    provider = SlowProvider()
    monkeypatch.setattr(registry, "get_adapter", lambda *args: provider)
    async with create_session() as first_session, create_session() as second_session:
        from app.database.models import User
        one = await first_session.get(User, user.telegram_id)
        two = await second_session.get(User, user.telegram_id)
        first = SimpleNamespace(data="duel:abc123:go", message=make_message(), answer=AsyncMock())
        second = SimpleNamespace(data="duel:abc123:go", message=make_message(), answer=AsyncMock())
        await asyncio.gather(group_duel.duel_action(first, state, first_session, one, settings),
                             group_duel.duel_action(second, state, second_session, two, settings))
    assert provider.calls == 2  # два хода одного запуска, не четыре


async def test_duel_memory_reused_only_for_same_user_and_group(session, user_factory, settings, fake_provider):
    from app.database.models import GroupDuelMemory
    user = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, user.telegram_id)
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    await configure_state(state, *choices[:2], topic="Старая тема")
    await session.commit()
    message = make_message()
    await group_duel._run_dialogue(message, session, state, user, settings, "abc123")
    saved = (await session.execute(select(GroupDuelMemory).where(GroupDuelMemory.user_id == user.telegram_id))).scalars().all()
    assert len(saved) == 2
    await configure_state(state, *choices[:2], topic="Новая тема")
    await group_duel._run_dialogue(message, session, state, user, settings, "abc123")
    new_first_messages = fake_provider.calls[2][1]
    assert any("Старая тема" in m.content and "тестовый ответ" in m.content for m in new_first_messages if m.role == "user" and isinstance(m.content, str))
    # Следующий запуск другого группового чата не получает контекст первого.
    other_state = make_state(user.telegram_id, chat_id=-5101)
    await configure_state(other_state, *choices[:2], topic="Независимая тема")
    other_message = make_message()
    other_message.chat.id = -5101
    await group_duel._run_dialogue(other_message, session, other_state, user, settings, "abc123")
    assert all("Старая тема" not in m.content for m in fake_provider.calls[4][1] if isinstance(m.content, str))


async def test_disabled_memory_not_read_or_written(session, user_factory, settings, fake_provider):
    from app.database.models import GroupDuelMemory, GroupPreferences
    from app.services.group_memory import save_duel_turn
    user = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, user.telegram_id)
    session.add(GroupPreferences(user_id=user.telegram_id, memory_enabled=False, style="normal", length="standard"))
    await save_duel_turn(session, -5100, user.telegram_id, "Старый секрет", "A", "сохранённый контекст")
    await session.commit()
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    await configure_state(state, *choices[:2], topic="Текущая тема")
    await state.update_data(confirmed_memory=False)
    await group_duel._run_dialogue(make_message(), session, state, user, settings, "abc123")
    assert len(fake_provider.calls) == 2
    assert all("Старый секрет" not in m.content for call in fake_provider.calls for m in call[1] if isinstance(m.content, str))
    stored = (await session.execute(select(GroupDuelMemory).where(GroupDuelMemory.user_id == user.telegram_id))).scalars().all()
    assert len(stored) == 1 and stored[0].topic == "Старый секрет"


async def test_turns_are_role_aware(session, user_factory, settings, fake_provider):
    user = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, user.telegram_id)
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    await configure_state(state, *choices[:2], turns=4)
    await session.commit()
    await group_duel._run_dialogue(make_message(), session, state, user, settings, "abc123")
    third = fake_provider.calls[2][1]
    transcript = [m for m in third if isinstance(m.content, str) and "тестовый ответ" in m.content]
    assert [m.role for m in transcript] == ["assistant", "user"]


async def test_stop_button_cancels_inflight_request_and_refunds(session, user_factory, settings, monkeypatch):
    import asyncio
    from app.ai import registry
    from app.database.models import User
    from app.database.session import create_session

    user = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, user.telegram_id)
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    await configure_state(state, *choices[:2], turns=4)
    await session.commit()
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    class HungProvider:
        calls = 0
        async def chat(self, model, messages, **kwargs):
            self.calls += 1
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    provider = HungProvider()
    monkeypatch.setattr(registry, "get_adapter", lambda *args: provider)
    async with create_session() as run_session, create_session() as stop_session:
        runner = await run_session.get(User, user.telegram_id)
        stopper = await stop_session.get(User, user.telegram_id)
        msg = make_message()
        launch = SimpleNamespace(data="duel:abc123:go", message=msg, answer=AsyncMock())
        task = asyncio.create_task(group_duel.duel_action(launch, state, run_session, runner, settings))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            stop = SimpleNamespace(data="duel:abc123:stop", message=msg, answer=AsyncMock())
            await asyncio.wait_for(group_duel.duel_action(stop, state, stop_session, stopper, settings), 5)
            await asyncio.wait_for(task, 5)
            assert cancelled.is_set() and provider.calls == 1
            assert "Останавливаю" in stop.answer.await_args.args[0]
            assert any("0/4" in (call.args[0] if call.args else "") for call in msg.answer.await_args_list)
            assert await state.get_state() is None
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    await session.refresh(user)
    assert Decimal(user.credits) == Decimal("1000")
    stats = (await session.execute(select(RequestStat).where(RequestStat.kind == "group_duel"))).scalars().all()
    assert len(stats) == 1 and stats[0].status == "error"


async def test_duel_stop_command_only_affects_author(session, user_factory, settings, monkeypatch):
    import asyncio
    from app.ai import registry
    from app.database.models import User
    from app.database.session import create_session

    author = await user_factory(user_id=settings.owner_id, credits="1000")
    other = await user_factory(user_id=8255, credits="1000")
    await link_private_account(session, author.telegram_id)
    choices = await group_duel._available_models(session, author, settings)
    state = make_state(author.telegram_id)
    await configure_state(state, *choices[:2], turns=2)
    await session.commit()
    entered = asyncio.Event()
    class HungProvider:
        async def chat(self, model, messages, **kwargs):
            entered.set()
            await asyncio.Event().wait()
    monkeypatch.setattr(registry, "get_adapter", lambda *args: HungProvider())
    async with create_session() as run_session:
        runner = await run_session.get(User, author.telegram_id)
        message = make_message()
        task = asyncio.create_task(group_duel._run_dialogue(message, run_session, state, runner, settings, "abc123"))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            other_msg = make_message()
            other_msg.from_user = SimpleNamespace(is_bot=False)
            other_msg.sender_chat = None
            await group_duel.command_duel_stop(other_msg, other)
            assert "нет запущенного" in other_msg.answer.await_args.args[0] and not task.done()
            owner_msg = make_message()
            owner_msg.from_user = SimpleNamespace(is_bot=False)
            owner_msg.sender_chat = None
            await group_duel.command_duel_stop(owner_msg, author)
            await asyncio.wait_for(task, 5)
            assert "Останавливаю" in owner_msg.answer.await_args.args[0]
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    await session.refresh(author)
    assert Decimal(author.credits) == Decimal("1000")


async def test_duel_absolute_timeout_refunds_and_does_not_launch_next(session, user_factory, settings, monkeypatch):
    import asyncio
    from app.ai import registry
    user = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, user.telegram_id)
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    await configure_state(state, *choices[:2], turns=4)
    await session.commit()
    monkeypatch.setattr(group_duel, "DUEL_TURN_TIMEOUT", 0.03)
    class HungProvider:
        calls = 0
        async def chat(self, model, messages, **kwargs):
            self.calls += 1
            await asyncio.Event().wait()
    provider = HungProvider()
    monkeypatch.setattr(registry, "get_adapter", lambda *args: provider)
    message = make_message()
    await asyncio.wait_for(group_duel._run_dialogue(message, session, state, user, settings, "abc123"), 3)
    await session.refresh(user)
    assert provider.calls == 1 and Decimal(user.credits) == Decimal("1000")
    assert any("таймаут" in (call.args[0] if call.args else "").lower() for call in message.answer.await_args_list)
    assert await state.get_state() is None


async def test_stop_fourth_turn_preserves_completed_charges_and_memory(session, user_factory, settings, monkeypatch):
    import asyncio
    from app.ai import registry
    from app.ai.providers.base import ChatResult, Usage
    from app.database.models import GroupDuelMemory, User
    from app.database.session import create_session
    user = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, user.telegram_id)
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    await configure_state(state, *choices[:2], turns=6)
    await session.commit()
    entered = asyncio.Event()
    class Provider:
        calls = 0
        async def chat(self, model, messages, **kwargs):
            self.calls += 1
            if self.calls == 4:
                entered.set()
                await asyncio.Event().wait()
            return ChatResult(text="Реплика", usage=Usage(tokens_in=20, tokens_out=10), latency_ms=1)
    provider = Provider()
    monkeypatch.setattr(registry, "get_adapter", lambda *args: provider)
    async with create_session() as run_session, create_session() as stop_session:
        author = await run_session.get(User, user.telegram_id)
        stopper = await stop_session.get(User, user.telegram_id)
        message = make_message()
        task = asyncio.create_task(group_duel._run_dialogue(message, run_session, state, author, settings, "abc123"))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            stop = SimpleNamespace(data="duel:abc123:stop", message=message, answer=AsyncMock())
            await group_duel.duel_action(stop, state, stop_session, stopper, settings)
            await asyncio.wait_for(task, 5)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    await session.refresh(user)
    stats = (await session.execute(select(RequestStat).where(RequestStat.kind == "group_duel").order_by(RequestStat.id))).scalars().all()
    assert [item.status for item in stats] == ["ok", "ok", "ok", "error"]
    assert Decimal(user.credits) == Decimal("1000") - sum(item.credits for item in stats)
    assert len((await session.execute(select(GroupDuelMemory).where(GroupDuelMemory.user_id == user.telegram_id))).scalars().all()) == 3
    assert provider.calls == 4
    assert any("3/6" in (call.args[0] if call.args else "") for call in message.answer.await_args_list)


async def test_duel_menu_updates_existing_message_and_keeps_topic_reply_flow(session, user_factory, settings):
    from app.utils.group_menu import show_menu
    user = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, user.telegram_id)
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    begin = make_message()
    begin.answer.return_value.message_id = 12345
    await group_duel._begin(begin, session, user, state)
    token = (await state.get_data())["token"]
    assert (await state.get_data())["menu_message_id"] == 12345
    menu = SimpleNamespace(chat=begin.chat, edit_text=AsyncMock(return_value=SimpleNamespace(message_id=12345)),
                           answer=AsyncMock(return_value=SimpleNamespace(message_id=22222)))
    async def action(value):
        callback = SimpleNamespace(data=f"duel:{token}:{value}", message=menu, answer=AsyncMock())
        await group_duel.duel_action(callback, state, session, user, settings)
    await action("a:0")
    await action(f"picka:{choices[0].id}")
    await action("b:0")
    await action(f"pickb:{choices[1].id}")
    await action("turns")
    assert menu.edit_text.await_count == 5
    menu.answer.assert_not_awaited()
    await action("topic")
    menu.answer.assert_awaited_once()  # ForceReply необходим при Privacy Mode
    assert (await state.get_data())["prompt_id"] == 22222
    reply = SimpleNamespace(chat=begin.chat, text="Обсудите космос",
        reply_to_message=SimpleNamespace(message_id=22222), answer=AsyncMock(),
        bot=SimpleNamespace(edit_message_text=AsyncMock(return_value=SimpleNamespace(message_id=12345))))
    await group_duel.receive_topic(reply, state, session, user)
    assert reply.bot.edit_message_text.await_args.kwargs["message_id"] == 12345
    assert "Обсудите космос" in reply.bot.edit_message_text.await_args.kwargs["text"]
    reply.answer.assert_not_awaited()
    await action("review")
    assert "Подтвердите" in menu.edit_text.await_args.args[0]
    assert menu.answer.await_count == 1


async def test_duel_estimated_cost_is_labeled_in_final_summary(session, user_factory, settings, monkeypatch):
    from app.ai import registry
    from app.ai.providers.base import ChatResult, Usage

    user = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, user.telegram_id)
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    await configure_state(state, *choices[:2])
    class WithoutUsage:
        async def chat(self, model, messages, **kwargs):
            return ChatResult(text="Ответ", usage=Usage())
    monkeypatch.setattr(registry, "get_adapter", lambda *args: WithoutUsage())
    await session.commit()
    message = make_message()
    await group_duel._run_dialogue(message, session, state, user, settings, "abc123")
    summary = message.answer.await_args.args[0]
    assert summary.count("(оценка)") == 2
    assert "Всего списано" in summary


async def test_cancellation_final_summary_explains_partial_charge(session, user_factory, settings, monkeypatch):
    import asyncio
    from app.ai import registry
    from app.ai.providers.base import ChatResult, Usage

    user = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, user.telegram_id)
    choices = await group_duel._available_models(session, user, settings)
    state = make_state(user.telegram_id)
    await configure_state(state, *choices[:2], turns=4)
    cancel = asyncio.Event()
    class StopAfterFirst:
        async def chat(self, model, messages, **kwargs):
            cancel.set()
            return ChatResult(text="Первый ответ", usage=Usage(tokens_in=20, tokens_out=10))
    monkeypatch.setattr(registry, "get_adapter", lambda *args: StopAfterFirst())
    await session.commit()
    message = make_message()
    await group_duel._run_dialogue(message, session, state, user, settings, "abc123", cancel_event=cancel)
    summary = message.answer.await_args.args[0]
    assert "1/4" in summary and "Причина остановки" in summary
    assert "Провайдер может учесть" in summary and "Всего списано" in summary
    assert len(message.answer.await_args_list) == 3
