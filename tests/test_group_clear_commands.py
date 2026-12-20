"""Очистка только выбранной группы с подтверждением и защитой от гонок."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import select

from app.ai import history
from app.database.models import DialogMessage, GroupDialog, GroupDuelMemory
from app.handlers import groups
from app.services import group_memory, group_requests


def make_message(user_id, chat_id=-8001, role="member"):
    return SimpleNamespace(chat=SimpleNamespace(id=chat_id, type="group"), text="/clear_my_group",
        from_user=SimpleNamespace(id=user_id, is_bot=False), sender_chat=None, reply_to_message=None,
        bot=SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(id=999, username="TestBot")),
                            get_chat_member=AsyncMock(return_value=SimpleNamespace(status=role))),
        answer=AsyncMock())


def callback_for(message, user_id, data=None):
    markup = message.answer.await_args.kwargs["reply_markup"]
    return SimpleNamespace(data=data or markup.inline_keyboard[0][0].callback_data,
        message=SimpleNamespace(chat=message.chat, edit_text=AsyncMock()),
        bot=message.bot, answer=AsyncMock(), from_user=SimpleNamespace(id=user_id))


async def seed_memory(session, user, chat):
    dialog = await groups._get_group_dialog(session, chat, user.telegram_id)
    await history.append_exchange(session, dialog, "групповой вопрос", "групповой ответ")
    await group_memory.save_duel_turn(session, chat, user.telegram_id, "Тема", "Модель", "реплика")
    return dialog.id


async def test_user_clear_only_own_history_in_current_group(session, user_factory, settings):
    user = await user_factory(user_id=9701)
    other = await user_factory(user_id=9702)
    personal = await history.new_dialog(session, user)
    await history.append_exchange(session, personal, "личное", "личный ответ")
    target = await seed_memory(session, user, -8001)
    other_group = await seed_memory(session, user, -8002)
    other_user = await seed_memory(session, other, -8001)
    await session.commit()
    msg = make_message(user.telegram_id)
    await groups.group_message(msg, session, user, settings)
    cb = callback_for(msg, user.telegram_id)
    await groups.group_clear_callback(cb, session, user, settings)
    assert "очищена" in cb.answer.await_args.args[0]
    remaining = (await session.execute(select(GroupDialog.dialog_id))).scalars().all()
    assert target not in remaining and {other_group, other_user} <= set(remaining)
    assert len((await session.execute(select(GroupDuelMemory))).scalars().all()) == 2
    assert (await session.execute(select(DialogMessage).where(DialogMessage.dialog_id == personal.id))).scalars().all()
    await groups.group_clear_callback(cb, session, user, settings)
    assert "устарело" in cb.answer.await_args.args[0]


async def test_admin_clear_all_requires_confirmation_and_current_permissions(session, user_factory, settings):
    admin = await user_factory(user_id=9703)
    other = await user_factory(user_id=9704)
    await seed_memory(session, admin, -8001)
    await seed_memory(session, other, -8001)
    keeper = await seed_memory(session, other, -8002)
    await session.commit()
    msg = make_message(admin.telegram_id, role="member")
    msg.text = "/clear_group_all"
    await groups.group_message(msg, session, admin, settings)
    assert "администратор" in msg.answer.await_args.args[0]
    msg.bot.get_chat_member.return_value.status = "administrator"
    await groups.group_message(msg, session, admin, settings)
    cb = callback_for(msg, admin.telegram_id)
    await groups.group_clear_callback(cb, session, other, settings)
    assert "другому" in cb.answer.await_args.args[0]
    msg.bot.get_chat_member.return_value.status = "member"
    await groups.group_clear_callback(cb, session, admin, settings)
    assert "не подтверждены" in cb.answer.await_args.args[0]
    assert len((await session.execute(select(GroupDialog).where(GroupDialog.chat_id == -8001))).scalars().all()) == 2
    msg.bot.get_chat_member.return_value.status = "administrator"
    await groups.group_clear_callback(cb, session, admin, settings)
    assert not (await session.execute(select(GroupDialog).where(GroupDialog.chat_id == -8001))).scalars().all()
    assert not (await session.execute(select(GroupDuelMemory).where(GroupDuelMemory.chat_id == -8001))).scalars().all()
    assert (await session.execute(select(GroupDialog).where(GroupDialog.dialog_id == keeper))).scalar_one_or_none()


async def test_clear_refuses_active_or_locked_and_group_gate_is_released(session, user_factory, settings):
    user = await user_factory(user_id=9705)
    await seed_memory(session, user, -8001)
    await session.commit()
    msg = make_message(user.telegram_id)
    await groups.group_message(msg, session, user, settings)
    cb = callback_for(msg, user.telegram_id)
    with group_requests.track(-8001):
        await groups.group_clear_callback(cb, session, user, settings)
        assert "завершения" in cb.answer.await_args.args[0]
    lock = groups._group_lock(-8001, user.telegram_id)
    async with lock:
        await groups.group_clear_callback(cb, session, user, settings)
        assert "завершения" in cb.answer.await_args.args[0]
        assert not group_requests.is_clearing(-8001)
    await groups.group_clear_callback(cb, session, user, settings)
    assert "очищена" in cb.answer.await_args.args[0]
    assert not group_requests.is_clearing(-8001)


async def test_requests_refused_during_clear(session, user_factory, settings):
    user = await user_factory(user_id=9706)
    from app.services.group_accounts import link_private_account
    await link_private_account(session, user.telegram_id)
    await session.commit()
    msg = make_message(user.telegram_id)
    msg.text = "/ai вопрос"
    assert group_requests.begin_clear(-8001)
    try:
        await groups.group_message(msg, session, user, settings)
        assert "идёт очистка" in msg.answer.await_args.args[0].lower()
    finally:
        group_requests.end_clear(-8001)
