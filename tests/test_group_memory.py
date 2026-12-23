"""Изоляция памяти, настройки и учёт контекста групповых ответов."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import select

from app.ai import history
from app.ai.providers.base import ChatResult, Usage
from app.database.models import AIModel, DialogMessage, GroupDialog, GroupDuelMemory, GroupModelSetting, GroupPreferences, GroupSettings
from app.handlers import groups
from app.services import group_memory
from app.services.group_accounts import link_private_account


async def test_duel_memory_is_per_group_and_user_and_bounded(session, user_factory):
    first = await user_factory(user_id=8401)
    second = await user_factory(user_id=8402)
    for i in range(15):
        await group_memory.save_duel_turn(session, -10, first.telegram_id, "Тема", "A", f"Ответ {i}" + "x" * 1200)
    await group_memory.save_duel_turn(session, -11, first.telegram_id, "Другая группа", "A", "другой контекст")
    await group_memory.save_duel_turn(session, -10, second.telegram_id, "Другой пользователь", "B", "чужой контекст")
    await session.commit()
    stored = (await session.execute(select(GroupDuelMemory).where(GroupDuelMemory.chat_id == -10, GroupDuelMemory.user_id == first.telegram_id))).scalars().all()
    assert len(stored) == group_memory.MEMORY_ROWS and all(len(row.content) <= 1000 for row in stored)
    context = await group_memory.previous_duel_turns(session, -10, first.telegram_id)
    assert len(context) == 6 and "Ответ 9" in context[0].content and "Ответ 14" in context[-1].content
    assert all("чужой контекст" not in row.content and "другой контекст" not in row.content for row in context)


async def test_clear_group_memory_keeps_personal_and_other_user(session, user_factory):
    user = await user_factory(user_id=8403)
    other = await user_factory(user_id=8404)
    personal = await history.new_dialog(session, user)
    await history.append_exchange(session, personal, "личное", "ответ")
    group_a = await groups._get_group_dialog(session, -10, user.telegram_id)
    group_b = await groups._get_group_dialog(session, -11, user.telegram_id)
    other_group = await groups._get_group_dialog(session, -10, other.telegram_id)
    for dialog in (group_a, group_b, other_group):
        await history.append_exchange(session, dialog, "группа", "ответ")
    await group_memory.save_duel_turn(session, -10, user.telegram_id, "тема", "A", "ответ")
    await group_memory.save_duel_turn(session, -10, other.telegram_id, "тема", "A", "чужой")
    await session.commit()
    await group_memory.clear_user_group_memory(session, user.telegram_id)
    await session.commit()
    assert (await session.execute(select(GroupDialog).where(GroupDialog.dialog_id == other_group.id))).scalar_one_or_none() is not None
    assert (await session.execute(select(GroupDialog).where(GroupDialog.user_id == user.telegram_id))).scalars().all() == []
    assert [m.content for m in (await session.execute(select(DialogMessage).where(DialogMessage.dialog_id == personal.id).order_by(DialogMessage.id))).scalars()] == ["личное", "ответ"]
    assert (await session.execute(select(GroupDuelMemory).where(GroupDuelMemory.user_id == user.telegram_id))).scalars().all() == []
    assert len((await session.execute(select(GroupDuelMemory).where(GroupDuelMemory.user_id == other.telegram_id))).scalars().all()) == 1
    assert user.active_dialog_id == personal.id


def make_message(user, text, reply=None):
    status = SimpleNamespace(edit_text=AsyncMock())
    bot = SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(id=999, username="TestBot")))
    return SimpleNamespace(chat=SimpleNamespace(id=-4000), from_user=SimpleNamespace(id=user.telegram_id, is_bot=False),
                           sender_chat=None, text=text, bot=bot, reply_to_message=reply,
                           answer=AsyncMock(return_value=status))


async def test_reply_quotes_bot_message_and_ignores_unaddressed(session, user_factory, settings, fake_provider):
    user = await user_factory(user_id=8405, credits="1000")
    await link_private_account(session, user.telegram_id)
    session.add(GroupSettings(chat_id=-4000, response_mode="all", payer_mode="sender"))
    await session.commit()
    for text in ("обычное сообщение", "@TestBot привет"):
        message = make_message(user, text)
        await groups.group_message(message, session, user, settings)
        message.answer.assert_not_awaited()
    assert not fake_provider.calls
    reply = SimpleNamespace(from_user=SimpleNamespace(id=999), text="Видимый предыдущий ответ", caption=None)
    message = make_message(user, "Поясни", reply)
    await groups.group_message(message, session, user, settings)
    assert fake_provider.calls
    sent = fake_provider.calls[-1][1]
    assert "Видимый предыдущий ответ" in sent[-1].content and "Поясни" in sent[-1].content
    assert any("контекст" in m.content.lower() for m in sent if m.role == "system" and isinstance(m.content, str))


async def test_memory_off_style_and_length_apply_without_recording(session, user_factory, settings, monkeypatch):
    from app.ai import registry
    user = await user_factory(user_id=8406, credits="1000")
    await link_private_account(session, user.telegram_id)
    session.add(GroupPreferences(user_id=user.telegram_id, style="friendly", length="short", memory_enabled=False))
    await session.commit()
    class Fake:
        calls = []
        async def chat(self, model, messages, **kwargs):
            self.calls.append((model, messages, kwargs))
            return ChatResult(text="ответ", usage=Usage(tokens_in=30, tokens_out=10), latency_ms=5)
    fake = Fake()
    monkeypatch.setattr(registry, "get_adapter", lambda *args: fake)
    await groups.group_message(make_message(user, "/ai привет"), session, user, settings)
    assert fake.calls and fake.calls[0][2]["max_tokens"] == 256
    assert any("дружелюбно" in m.content.lower() for m in fake.calls[0][1] if m.role == "system" and isinstance(m.content, str))
    assert (await session.execute(select(GroupDialog).where(GroupDialog.user_id == user.telegram_id))).scalars().all() == []
    assert (await session.execute(select(DialogMessage))).scalars().all() == []


async def test_personal_model_does_not_override_owner_sponsored_group(session, user_factory, settings, fake_provider):
    from app.handlers.group_duel import _available_models
    owner = await user_factory(user_id=settings.owner_id, credits="1000")
    user = await user_factory(user_id=8407, plan="pro", credits="1000")
    await link_private_account(session, user.telegram_id)
    models = await _available_models(session, user, settings)
    assert len(models) >= 2
    group_model, personal_model = models[:2]
    session.add(GroupSettings(chat_id=-4000, response_mode="mention", payer_mode="owner"))
    session.add(GroupModelSetting(chat_id=-4000, model_id=group_model.id))
    session.add(GroupPreferences(user_id=user.telegram_id, model_id=personal_model.id, style="normal", length="standard", memory_enabled=True))
    await session.commit()
    await groups.group_message(make_message(user, "/ai вопрос"), session, user, settings)
    assert fake_provider.calls[-1][0] == group_model.slug
    await session.refresh(owner)
    await session.refresh(user)
    assert Decimal(owner.credits) < Decimal("1000") and Decimal(user.credits) == Decimal("1000")


async def test_personal_group_preferences_menu_and_toggle(session, user_factory):
    from app.handlers import group_preferences
    user = await user_factory(user_id=8410)
    callback = SimpleNamespace(data="gp:memory", message=SimpleNamespace(answer=AsyncMock()), answer=AsyncMock())
    await group_preferences.group_preferences_toggle(callback, session, user)
    prefs = await session.get(GroupPreferences, user.telegram_id)
    assert not prefs.memory_enabled
    assert "Память: выключена" in callback.message.answer.await_args.args[0]
    callback.data = "gp:style"
    await group_preferences.group_preferences_toggle(callback, session, user)
    assert prefs.style == "friendly"
    callback.data = "gp:length"
    await group_preferences.group_preferences_toggle(callback, session, user)
    assert prefs.length == "short"


async def test_group_memory_cannot_be_cleared_during_request(session, user_factory):
    from app.handlers import group_preferences
    user = await user_factory(user_id=8411)
    await group_memory.save_duel_turn(session, -10, user.telegram_id, "Тема", "A", "Ответ")
    await session.commit()
    callback = SimpleNamespace(message=SimpleNamespace(answer=AsyncMock()), answer=AsyncMock())
    lock = groups._group_lock(-10, user.telegram_id)
    await lock.acquire()
    try:
        await group_preferences.group_preferences_clear(callback, session, user)
    finally:
        lock.release()
    assert "дождитесь" in callback.answer.await_args.args[0].lower()
    assert len(await group_memory.previous_duel_turns(session, -10, user.telegram_id)) == 1
    await group_preferences.group_preferences_clear(callback, session, user)
    assert await group_memory.previous_duel_turns(session, -10, user.telegram_id) == []


async def test_personal_model_used_when_sender_pays(session, user_factory, settings, fake_provider):
    from app.handlers.group_duel import _available_models
    user = await user_factory(user_id=8412, plan="pro", credits="1000")
    await link_private_account(session, user.telegram_id)
    models = await _available_models(session, user, settings)
    group_model, personal_model = models[:2]
    session.add(GroupModelSetting(chat_id=-4000, model_id=group_model.id))
    session.add(GroupPreferences(user_id=user.telegram_id, model_id=personal_model.id, style="normal", length="standard", memory_enabled=True))
    await session.commit()
    await groups.group_message(make_message(user, "/ai вопрос"), session, user, settings)
    assert fake_provider.calls[-1][0] == personal_model.slug


async def test_group_preferences_edit_existing_message_instead_of_sending(session, user_factory):
    from app.handlers import group_preferences
    user = await user_factory(user_id=81901)
    callback = SimpleNamespace(data='gp:memory', message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()), answer=AsyncMock())
    await group_preferences.group_preferences_toggle(callback, session, user)
    callback.message.edit_text.assert_awaited_once()
    callback.message.answer.assert_not_awaited()
    assert 'Память: выключена' in callback.message.edit_text.await_args.args[0]


async def test_group_preferences_not_modified_does_not_create_duplicate(session, user_factory):
    from aiogram.exceptions import TelegramBadRequest
    from app.handlers import group_preferences
    user = await user_factory(user_id=81902)
    callback = SimpleNamespace(data='gp:home', message=SimpleNamespace(
        edit_text=AsyncMock(side_effect=TelegramBadRequest(method=SimpleNamespace(), message='message is not modified')),
        answer=AsyncMock()), answer=AsyncMock())
    await group_preferences.group_preferences_home(callback, session, user)
    callback.message.answer.assert_not_awaited()
    callback.answer.assert_awaited_once()
