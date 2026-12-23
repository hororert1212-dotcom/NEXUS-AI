"""Оформление основных экранов без отправки сообщений в Telegram."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.database.repositories import dialogs
from app.handlers import chat, profile, settings as settings_handler, start, subscriptions
from app.keyboards.main_menu import main_menu
from app.keyboards.user import chat_kb


def callback(data='m:menu'):
    return SimpleNamespace(data=data, message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()), answer=AsyncMock())


async def test_menu_is_compact_safe_and_preserves_navigation(session, user_factory, settings):
    user = await user_factory(user_id=77301, credits='123.456')
    user.first_name = '<Админ & друг>'
    await session.flush()
    text = await start.menu_text(session, user, settings)
    assert '&lt;Админ &amp; друг&gt;' in text
    assert '123.456 NC' in text and '<b>NEXUS AI</b>' in text
    kb = main_menu(user, settings)
    assert [b.callback_data for b in kb.inline_keyboard[0]] == ['m:chat']
    buttons = {b.callback_data for row in kb.inline_keyboard for b in row}
    assert {'m:generate', 'm:photo', 'm:docs', 'm:history', 'm:account', 's:buy_credits', 's:promo', 'm:support', 'm:settings'} <= buttons
    assert 'a:dash' not in buttons


async def test_profile_html_escapes_names_and_shows_precise_balance(session, user_factory, settings):
    user = await user_factory(user_id=77302, credits='12.345')
    user.first_name = '<b>имя & тест</b>'
    user.username = 'name&test'
    cb = callback()
    await profile.show_profile(cb, session, user, settings)
    args = cb.message.edit_text.await_args
    text = args.args[0]
    assert args.kwargs['parse_mode'] == 'HTML'
    assert '&lt;b&gt;имя &amp; тест&lt;/b&gt;' in text and 'name&amp;test' in text
    assert '12.345 NC' in text


async def test_dialog_preview_escapes_user_text(session, user_factory, settings):
    user = await user_factory(user_id=77303)
    dialog = await dialogs.create_dialog(session, user.telegram_id, title='<title> &')
    await dialogs.append_message(session, dialog.id, 'user', '<script> & текст')
    await session.flush()
    cb = callback(f'c:dialog:{dialog.id}')
    await chat.cb_open_dialog(cb, session, user, settings)
    sent = cb.message.answer.await_args
    assert sent.kwargs['parse_mode'] == 'HTML'
    assert '&lt;title&gt; &amp;' in sent.args[0] and '&lt;script&gt; &amp; текст' in sent.args[0]


async def test_settings_and_subscriptions_render_html_without_changing_payments(session, user_factory, settings):
    from app.services import settings_service
    user = await user_factory(user_id=77304, credits='5')
    await settings_service.set_value(session, 'payments_enabled', True)
    cb = callback()
    await settings_handler.show_settings(cb, session, user)
    assert cb.message.edit_text.await_args.kwargs['parse_mode'] == 'HTML'
    await subscriptions.show_subscriptions(cb, session, user, settings)
    assert cb.message.edit_text.await_args.kwargs['parse_mode'] == 'HTML'
    assert await settings_service.payments_enabled(session)
    assert settings.price_stars_for('trial') == 9


async def test_notifications_display_actual_state(session, user_factory):
    user = await user_factory(user_id=77305)
    user.notify_limits = False
    cb = callback()
    await profile.cb_notify(cb, user)
    markup = cb.message.edit_text.await_args.kwargs['reply_markup']
    assert '❌' in markup.inline_keyboard[0][0].text


def test_long_model_name_does_not_hide_other_chat_buttons():
    kb = chat_kb('очень-длинное-название-модели-' * 4)
    buttons = [button for row in kb.inline_keyboard for button in row]
    assert len(buttons[0].text) < 50
    assert {'c:memory', 'c:new', 'c:regen', 'm:menu'} <= {button.callback_data for button in buttons}


async def test_default_model_navigation_edits_existing_menu(session, user_factory, settings, monkeypatch):
    from app.ai import router as ai_router
    user = await user_factory(user_id=77306)
    monkeypatch.setattr(ai_router, 'list_for_user', AsyncMock(return_value=[]))
    cb = callback('u:default_models:0')
    cb.message.chat = SimpleNamespace(type='private', id=user.telegram_id)
    await settings_handler.default_models(cb, session, user, settings)
    cb.message.edit_text.assert_awaited_once()
    cb.message.answer.assert_not_awaited()
    cb.answer.assert_awaited_once()


async def test_language_selection_persists_and_translates_main_menu(session, user_factory, settings):
    from app.services.interface_language import language
    user = await user_factory(user_id=77307)
    cb = callback('u:language:kk')
    cb.message.chat = SimpleNamespace(type='private', id=user.telegram_id)
    await settings_handler.language_pick(cb, session, user)
    assert await language(session, user.telegram_id) == 'kk'
    assert 'Баптаулар' in cb.message.edit_text.await_args.args[0]
    markup = main_menu(user, settings, lang='kk')
    assert 'Баптаулар' in [b.text for row in markup.inline_keyboard for b in row if b.callback_data == 'm:settings'][0]
    text = await start.menu_text(session, user, settings)
    assert 'Сәлем' in text
