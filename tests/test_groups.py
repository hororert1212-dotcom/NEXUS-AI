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
    ("обычный текст", False, "all", None),
    ("@TestBot привет", False, "mention", None),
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
    assert (await session.get(GroupSettings, -1001)).response_mode == "mention"


async def test_owner_cannot_accidentally_sponsor_all_mode(session, user_factory, settings):
    owner = await user_factory(user_id=settings.owner_id)
    session.add(GroupSettings(chat_id=-1001, response_mode="all", payer_mode="sender"))
    await session.commit()
    callback = make_callback(-1001, owner.telegram_id, "g:payer")
    await groups.group_settings_callback(callback, session, owner, settings)
    assert (await session.get(GroupSettings, -1001)).payer_mode == "owner"
    assert groups._directed_text("обычное сообщение", "TestBot", False, "all") is None


async def test_group_non_admin_cannot_change_mode(session, user_factory, settings):
    member = await user_factory(user_id=8106)
    session.add(GroupSettings(chat_id=-1001, response_mode="mention", payer_mode="sender"))
    await session.commit()
    callback = make_callback(-1001, member.telegram_id, "g:mode", role="member")
    await groups.group_settings_callback(callback, session, member, settings)
    assert (await session.get(GroupSettings, -1001)).response_mode == "mention"


async def test_group_message_uses_group_history_not_personal(session, user_factory, settings, fake_provider):
    user = await user_factory(user_id=8107, credits="1000")
    from app.services.group_accounts import link_private_account
    await link_private_account(session, user.telegram_id)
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
    assert "NC) (автор)" in message.answer.await_args.args[0]
    assert "₽" in message.answer.await_args.args[0]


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


async def test_private_start_links_same_telegram_id(session, user_factory, settings, monkeypatch):
    from app.database.models import GroupAccountLink
    from app.handlers import start
    user = await user_factory(user_id=8210)
    show_menu = AsyncMock()
    monkeypatch.setattr(start, "show_menu", show_menu)
    message = SimpleNamespace(chat=SimpleNamespace(type="private"))
    await start.cmd_start(message, session, user, settings)
    await start.cmd_start(message, session, user, settings)
    assert await session.get(GroupAccountLink, user.telegram_id) is not None
    assert show_menu.await_count == 2


async def test_unlinked_user_cannot_spend_in_group(session, user_factory, settings, fake_provider):
    user = await user_factory(user_id=8211, credits="1000")
    bot = SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(id=999, username="TestBot")))
    message = SimpleNamespace(chat=SimpleNamespace(id=-4000), from_user=SimpleNamespace(id=user.telegram_id, is_bot=False),
                              sender_chat=None, text="/ai привет", bot=bot, reply_to_message=None, answer=AsyncMock())
    await groups.group_message(message, session, user, settings)
    assert not fake_provider.calls
    assert "/start" in message.answer.await_args.args[0]
    await session.refresh(user)
    assert Decimal(user.credits) == Decimal("1000")


async def test_group_model_selected_and_used(session, user_factory, settings, fake_provider):
    from app.services.group_accounts import link_private_account
    from app.handlers.group_duel import _available_models
    from app.database.models import GroupModelSetting
    owner = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, owner.telegram_id)
    models = await _available_models(session, owner, settings)
    selected = models[-1]
    cb = make_callback(-4000, owner.telegram_id, f"g:model:{selected.id}")
    cb.message.answer = AsyncMock()
    await groups.group_model_select(cb, session, owner, settings)
    assert (await session.get(GroupModelSetting, -4000)).model_id == selected.id
    bot = SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(id=999, username="TestBot")))
    status = SimpleNamespace(edit_text=AsyncMock())
    message = SimpleNamespace(chat=SimpleNamespace(id=-4000), from_user=SimpleNamespace(id=owner.telegram_id, is_bot=False),
                              sender_chat=None, text="/ai привет", bot=bot, reply_to_message=None, answer=AsyncMock(return_value=status))
    await groups.group_message(message, session, owner, settings)
    assert fake_provider.calls[-1][0] == selected.slug


async def test_admin_cannot_switch_group_model_when_owner_pays(session, user_factory, settings):
    from app.handlers.group_duel import _available_models
    from app.database.models import GroupModelSetting
    admin = await user_factory(user_id=8212, plan="pro")
    models = await _available_models(session, admin, settings)
    session.add(GroupSettings(chat_id=-4000, response_mode="mention", payer_mode="owner"))
    await session.commit()
    cb = make_callback(-4000, admin.telegram_id, f"g:model:{models[0].id}")
    cb.message.answer = AsyncMock()
    await groups.group_model_select(cb, session, admin, settings)
    assert await session.get(GroupModelSetting, -4000) is None
    assert "только он" in cb.answer.await_args.args[0]


async def test_bot_welcomes_when_added():
    bot = SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(username="TestBot")), send_message=AsyncMock())
    event = SimpleNamespace(old_chat_member=SimpleNamespace(status="left"), new_chat_member=SimpleNamespace(status="member"),
                            chat=SimpleNamespace(id=-4000), bot=bot)
    await groups.on_added_to_group(event)
    text = bot.send_message.await_args.args[1]
    assert "/start" in text and "/ai" in text and "/group_settings" in text and "/duel" in text
    bot.send_message.assert_awaited_once()
    markup = bot.send_message.await_args.kwargs['reply_markup']
    buttons = [b for row in markup.inline_keyboard for b in row]
    assert any(b.url == 'https://t.me/TestBot?start=group' for b in buttons)
    assert {'g:menu:ask', 'g:my_persona', 'g:menu:history', 'duelnew',
            'g:menu:clearme', 'g:menu:admin', 'g:menu:help'} <= {b.callback_data for b in buttons}
    assert 'g:menu:home' not in {b.callback_data for b in buttons}


async def test_old_welcome_button_opens_menu_in_same_message(session, user_factory):
    user = await user_factory(user_id=8213)
    message = SimpleNamespace(chat=SimpleNamespace(id=-4000),
        text='👋 Я NEXUS AI. Чтобы пользоваться мной в группе:\nСтарое приветствие',
        edit_text=AsyncMock(), answer=AsyncMock())
    callback = SimpleNamespace(message=message, answer=AsyncMock(),
        bot=SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(username='TestBot'))))
    await groups.group_main_menu(callback, session, user)
    message.edit_text.assert_awaited_once()
    message.answer.assert_not_awaited()
    assert '👥 Меню группы · NEXUS AI' in message.edit_text.await_args.args[0]
    buttons = [b for row in message.edit_text.await_args.kwargs['reply_markup'].inline_keyboard for b in row]
    assert any(b.callback_data == 'g:menu:ask' for b in buttons)


async def test_old_sqlite_schema_keeps_settings_when_new_tables_created(tmp_path):
    import sqlite3
    from app.database.session import dispose_db, init_db, set_engine

    path = tmp_path / "existing.db"
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE group_settings (chat_id BIGINT PRIMARY KEY, response_mode VARCHAR(16) NOT NULL, payer_mode VARCHAR(16) NOT NULL)")
        con.execute("INSERT INTO group_settings VALUES (-77, 'all', 'sender')")
    set_engine(f"sqlite+aiosqlite:///{path}")
    try:
        await init_db()
    finally:
        await dispose_db()
    with sqlite3.connect(path) as con:
        assert con.execute("SELECT response_mode, payer_mode FROM group_settings WHERE chat_id = -77").fetchone() == ("all", "sender")
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"group_model_settings", "group_account_links"} <= tables


async def test_all_mode_ignores_unlinked_ordinary_messages_without_spam(session, user_factory, settings, fake_provider):
    user = await user_factory(user_id=8240, credits="1000")
    session.add(GroupSettings(chat_id=-4000, response_mode="all", payer_mode="sender"))
    await session.commit()
    bot = SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(id=999, username="TestBot")))
    message = SimpleNamespace(chat=SimpleNamespace(id=-4000), from_user=SimpleNamespace(id=user.telegram_id, is_bot=False),
                              sender_chat=None, text="обычное сообщение", bot=bot, reply_to_message=None, answer=AsyncMock())
    await groups.group_message(message, session, user, settings)
    message.answer.assert_not_awaited()
    assert not fake_provider.calls


async def test_queued_group_request_rechecks_payer_after_wait(session, user_factory, settings, fake_provider):
    import asyncio
    from app.database.session import create_session
    from app.services.group_accounts import link_private_account

    owner = await user_factory(user_id=settings.owner_id, credits="1000")
    sender = await user_factory(user_id=8241, credits="1000")
    await link_private_account(session, sender.telegram_id)
    session.add(GroupSettings(chat_id=-4000, response_mode="mention", payer_mode="owner"))
    await session.commit()
    bot = SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(id=999, username="TestBot")))
    status = SimpleNamespace(edit_text=AsyncMock())
    message = SimpleNamespace(chat=SimpleNamespace(id=-4000), from_user=SimpleNamespace(id=sender.telegram_id, is_bot=False),
                              sender_chat=None, text="/ai вопрос", bot=bot, reply_to_message=None, answer=AsyncMock(return_value=status))
    lock = groups._group_lock(-4000, sender.telegram_id)
    await lock.acquire()
    try:
        async with create_session() as request_session:
            queued_user = await request_session.get(User, sender.telegram_id)
            task = asyncio.create_task(groups.group_message(message, request_session, queued_user, settings))
            await asyncio.sleep(0.05)
            config = await session.get(GroupSettings, -4000, populate_existing=True)
            config.payer_mode = "sender"
            await session.commit()
            lock.release()
            await task
    finally:
        if lock.locked():
            lock.release()
    await session.refresh(owner)
    await session.refresh(sender)
    assert Decimal(owner.credits) == Decimal("1000")
    assert Decimal(sender.credits) < Decimal("1000")


async def test_deleted_group_model_does_not_silently_fall_back(session, user_factory, settings, fake_provider):
    from app.database.models import AIModel, GroupModelSetting
    from app.services.group_accounts import link_private_account

    owner = await user_factory(user_id=settings.owner_id, credits="1000")
    await link_private_account(session, owner.telegram_id)
    model = (await session.execute(select(AIModel))).scalars().first()
    session.add(GroupModelSetting(chat_id=-4000, model_id=model.id))
    await session.commit()
    await session.delete(model)
    await session.commit()
    selection = await session.get(GroupModelSetting, -4000, populate_existing=True)
    assert selection is not None and selection.model_id is None
    bot = SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(id=999, username="TestBot")))
    message = SimpleNamespace(chat=SimpleNamespace(id=-4000), from_user=SimpleNamespace(id=owner.telegram_id, is_bot=False),
                              sender_chat=None, text="/ai привет", bot=bot, reply_to_message=None, answer=AsyncMock())
    await groups.group_message(message, session, owner, settings)
    assert not fake_provider.calls
    assert "недоступна" in message.answer.await_args.args[0]


async def test_group_model_menu_reuses_settings_message(session, user_factory, settings):
    owner = await user_factory(user_id=settings.owner_id)
    callback = make_callback(-1001, owner.telegram_id, "g:models:0")
    callback.message.edit_text = AsyncMock()
    callback.message.answer = AsyncMock()
    await groups.group_model_list(callback, session, owner, settings)
    assert "Модель группы" in callback.message.edit_text.await_args.args[0]
    callback.message.answer.assert_not_awaited()
    callback.data = "g:model:0"
    await groups.group_model_select(callback, session, owner, settings)
    assert "Настройки этой группы" in callback.message.edit_text.await_args.args[0]
    callback.message.answer.assert_not_awaited()


async def test_group_settings_render_selected_language(session, user_factory, settings):
    from app.handlers.groups import _show_settings
    from app.services.settings_service import set_value
    user = await user_factory(user_id=8117)
    await set_value(session, f'interface_language:{user.telegram_id}', 'en')
    message = SimpleNamespace(chat=SimpleNamespace(id=-8117), answer=AsyncMock())
    await _show_settings(message, session, settings, user.telegram_id)
    assert 'Settings for this group' in message.answer.await_args.args[0]
    kb = message.answer.await_args.kwargs['reply_markup']
    assert any(button.text == '📚 Group history' for row in kb.inline_keyboard for button in row)
