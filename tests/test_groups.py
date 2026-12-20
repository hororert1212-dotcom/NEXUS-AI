"""Групповой режим: доступ, изоляция истории и оплата."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.ai import history
from app.database.models import GroupSettings, User
from app.database.repositories.dialogs import list_dialogs
from app.handlers import groups
from app.services import chat_service


@pytest.mark.parametrize("text,reply,mode,expected", [
    ("обычный текст", False, "mention", None),
    ("обычный текст", False, "all", "обычный текст"),
    ("@TestBot привет", False, "mention", "привет"),
    ("продолжай", True, "mention", "продолжай"),
    ("/ai@OtherBot привет", False, "all", None),
    ("/ai@TestBot привет", False, "mention", "привет"),
    ("/start", False, "all", None),
    ("/ai", False, "mention", ""),
])
def test_group_trigger(text, reply, mode, expected):
    assert groups._directed_text(text, "TestBot", reply, mode) == expected


async def test_group_dialogs_are_isolated_from_private(session, user_factory):
    user = await user_factory(user_id=8101, credits="1000")
    personal = await history.new_dialog(session, user)
    await history.append_exchange(session, personal, "ЛИЧНЫЙ СЕКРЕТ", "частный ответ")
    active_id = user.active_dialog_id
    group_a = await groups._get_group_dialog(session, -1001, user.telegram_id)
    group_b = await groups._get_group_dialog(session, -1002, user.telegram_id)
    assert group_a.id != group_b.id != personal.id
    assert user.active_dialog_id == active_id
    assert "ЛИЧНЫЙ СЕКРЕТ" not in [m.content for m in await history.build_messages(session, group_a, "вопрос")]
    assert await history.switch_dialog(session, user, group_a.id) is None
    assert [d.id for d in await list_dialogs(session, user.telegram_id)] == [personal.id]
    assert (await groups._get_group_dialog(session, -1001, user.telegram_id)).id == group_a.id


async def test_group_owner_pays_sender_limits_apply(session, user_factory, settings, fake_provider):
    owner = await user_factory(user_id=settings.owner_id, credits="1000")
    sender = await user_factory(user_id=8102, credits="0")
    dialog = await groups._get_group_dialog(session, -1001, sender.telegram_id)
    await session.commit()
    outcome = await chat_service.handle_text(session, sender, settings, "привет из группы",
                                            kind="group_chat", dialog_override=dialog,
                                            payer_id=owner.telegram_id)
    await session.refresh(owner)
    await session.refresh(sender)
    assert outcome.ok and outcome.credits_spent > 0
    assert Decimal(owner.credits) == Decimal("1000") - outcome.credits_spent
    assert Decimal(sender.credits) == 0
    assert sender.requests_total == 1
    assert sender.active_dialog_id is None


async def test_owner_insufficient_balance_not_leaked(session, user_factory, settings, fake_provider):
    owner = await user_factory(user_id=settings.owner_id, credits="0.01")
    sender = await user_factory(user_id=8103, credits="1000")
    dialog = await groups._get_group_dialog(session, -1001, sender.telegram_id)
    await session.commit()
    outcome = await chat_service.handle_text(session, sender, settings, "привет", dialog_override=dialog, payer_id=owner.telegram_id)
    assert not outcome.ok and outcome.error_kind == "insufficient_credits"
    assert "0.01" not in outcome.user_error
    await session.refresh(owner)
    assert Decimal(owner.credits) == Decimal("0.010")


def make_callback(chat_id, user_id, action, role="administrator"):
    message = SimpleNamespace(chat=SimpleNamespace(id=chat_id), edit_reply_markup=AsyncMock())
    bot = SimpleNamespace(get_chat_member=AsyncMock(return_value=SimpleNamespace(status=role)))
    return SimpleNamespace(message=message, bot=bot, data=action, answer=AsyncMock())


async def test_group_admin_cannot_enable_owner_pays(session, user_factory, settings):
    admin = await user_factory(user_id=8104)
    session.add(GroupSettings(chat_id=-1001, response_mode="mention", payer_mode="sender"))
    await session.commit()
    callback = make_callback(-1001, admin.telegram_id, "g:payer")
    await groups.group_settings_callback(callback, session, admin, settings)
    config = await session.get(GroupSettings, -1001)
    assert config.payer_mode == "sender"
    assert "владелец" in callback.answer.await_args.args[0].lower()


async def test_only_owner_can_enable_all_if_owner_pays(session, user_factory, settings):
    admin = await user_factory(user_id=8105)
    owner = await user_factory(user_id=settings.owner_id)
    session.add(GroupSettings(chat_id=-1001, response_mode="mention", payer_mode="owner"))
    await session.commit()
    callback = make_callback(-1001, admin.telegram_id, "g:mode")
    await groups.group_settings_callback(callback, session, admin, settings)
    config = await session.get(GroupSettings, -1001)
    assert config.response_mode == "mention"
    await session.refresh(owner)
    callback = make_callback(-1001, owner.telegram_id, "g:mode")
    await groups.group_settings_callback(callback, session, owner, settings)
    assert (await session.get(GroupSettings, -1001)).response_mode == "all"


async def test_owner_cannot_accidentally_sponsor_all_mode(session, user_factory, settings):
    owner = await user_factory(user_id=settings.owner_id)
    session.add(GroupSettings(chat_id=-1001, response_mode="all", payer_mode="sender"))
    await session.commit()
    callback = make_callback(-1001, owner.telegram_id, "g:payer")
    await groups.group_settings_callback(callback, session, owner, settings)
    assert (await session.get(GroupSettings, -1001)).payer_mode == "sender"
    assert "Сначала" in callback.answer.await_args.args[0]


async def test_group_non_admin_cannot_change_mode(session, user_factory, settings):
    member = await user_factory(user_id=8106)
    session.add(GroupSettings(chat_id=-1001, response_mode="mention", payer_mode="sender"))
    await session.commit()
    callback = make_callback(-1001, member.telegram_id, "g:mode", role="member")
    await groups.group_settings_callback(callback, session, member, settings)
    assert (await session.get(GroupSettings, -1001)).response_mode == "mention"


async def test_group_message_uses_group_history_not_personal(session, user_factory, settings, fake_provider):
    user = await user_factory(user_id=8107, credits="1000")
    personal = await history.new_dialog(session, user)
    await history.append_exchange(session, personal, "личный секрет", "личный ответ")
    personal_id = personal.id
    await session.commit()
    status = SimpleNamespace(edit_text=AsyncMock())
    bot = SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(id=999, username="TestBot")))
    message = SimpleNamespace(
        chat=SimpleNamespace(id=-4000, type="group"),
        from_user=SimpleNamespace(id=user.telegram_id, is_bot=False),
        sender_chat=None, text="/ai вопрос", bot=bot,
        reply_to_message=None, answer=AsyncMock(return_value=status),
    )
    await groups.group_message(message, session, user, settings)
    assert fake_provider.calls
    prompt_messages = fake_provider.calls[-1][1]
    assert "личный секрет" not in [m.content for m in prompt_messages]
    assert prompt_messages[-1].content == "вопрос"
    assert user.active_dialog_id == personal_id
    assert message.answer.await_count >= 2
    assert "NC (автор)" in message.answer.await_args.args[0]


async def test_group_does_not_process_unaddressed_message(session, user_factory, settings, fake_provider):
    user = await user_factory(user_id=8108, credits="1000")
    bot = SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(id=999, username="TestBot")))
    message = SimpleNamespace(chat=SimpleNamespace(id=-4000),
        from_user=SimpleNamespace(id=user.telegram_id, is_bot=False), sender_chat=None,
        text="обычное сообщение", bot=bot, reply_to_message=None, answer=AsyncMock())
    await groups.group_message(message, session, user, settings)
    assert not fake_provider.calls
    message.answer.assert_not_awaited()


async def test_group_provider_error_refunds_owner(session, user_factory, settings, fake_provider_factory):
    from app.ai.providers.base import ProviderError, ProviderErrorKind
    fake_provider_factory(fail_with=ProviderError(ProviderErrorKind.UNAVAILABLE, "offline"))
    owner = await user_factory(user_id=settings.owner_id, credits="1000")
    sender = await user_factory(user_id=8109, credits="0")
    dialog = await groups._get_group_dialog(session, -1001, sender.telegram_id)
    await session.commit()
    result = await chat_service.handle_text(session, sender, settings, "привет", dialog_override=dialog, payer_id=owner.telegram_id)
    await session.refresh(owner)
    assert not result.ok and result.error_kind == "unavailable"
    assert Decimal(owner.credits) == Decimal("1000")


async def test_auth_blocks_group_user_and_reports_reason(session, user_factory, monkeypatch):
    from datetime import datetime, timedelta
    from aiogram.types import Chat, Message, User as TelegramUser
    from app.middlewares.auth import AuthMiddleware

    user = await user_factory(user_id=8110)
    user.blocked_until = datetime.utcnow() + timedelta(hours=1)
    user.block_reason = "тест"
    await session.commit()
    event = Message(message_id=1, date=datetime.utcnow(), chat=Chat(id=-1000, type="group"),
                    from_user=TelegramUser(id=8110, is_bot=False, first_name="X"), text="/ai привет")
    middleware = AuthMiddleware()
    answer = AsyncMock()
    handler = AsyncMock()
    monkeypatch.setattr(middleware, "_answer", answer)
    await middleware(handler, event, {})
    handler.assert_not_awaited()
    assert "Причина: тест" in answer.await_args.args[1]
