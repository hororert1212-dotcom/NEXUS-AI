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


async def test_chat_and_currency_screens_use_selected_language(session, user_factory, settings):
    from app.services.settings_service import set_value
    user = await user_factory(user_id=77308)
    await set_value(session, f'interface_language:{user.telegram_id}', 'en')
    cb = callback('m:chat')
    cb.message.chat = SimpleNamespace(type='private', id=user.telegram_id)
    # Используем настоящий aiogram CallbackQuery-путь через isinstаnce не требуется для проверки клавиатуры.
    keyboard = chat_kb('AUTO', 'en')
    assert 'Model' in keyboard.inline_keyboard[0][0].text
    await settings_handler.currencies_menu(cb, session, user)
    assert 'Display currency' in cb.message.edit_text.await_args.args[0]
    await set_value(session, f'interface_language:{user.telegram_id}', 'kk')
    await settings_handler.currencies_menu(cb, session, user)
    assert 'Көрсету валютасы' in cb.message.edit_text.await_args.args[0]


async def test_translated_chat_profile_and_sections(session, user_factory, settings):
    from app.services.settings_service import set_value
    user = await user_factory(user_id=77309)
    await set_value(session, f'interface_language:{user.telegram_id}', 'en')
    event = SimpleNamespace(answer=AsyncMock())
    await chat._show_chat(event, session, user, settings)
    assert '<b>AI chat</b>' in event.answer.await_args.args[0]
    markup = event.answer.await_args.kwargs['reply_markup']
    assert 'Model' in markup.inline_keyboard[0][0].text
    cb = callback('m:profile')
    await profile.show_profile(cb, session, user, settings)
    assert '<b>Profile</b>' in cb.message.edit_text.await_args.args[0]
    cb.data = 'm:docs'
    await start.cb_section(cb, session, user)
    assert '<b>Documents</b>' in cb.message.edit_text.await_args.args[0]
    await set_value(session, f'interface_language:{user.telegram_id}', 'kk')
    await chat._show_chat(event, session, user, settings)
    assert '<b>ЖИ чаты</b>' in event.answer.await_args.args[0]
    await start.cb_section(cb, session, user)
    assert '<b>Құжаттар</b>' in cb.message.edit_text.await_args.args[0]


async def test_subscriptions_show_actual_prices_and_credits_in_english_and_kazakh(session, user_factory, settings):
    from app.services.settings_service import set_value
    user = await user_factory(user_id=77310)
    cb = callback('m:subs')
    for lang, title in [('en', 'Subscriptions and NC'), ('kk', 'Жазылымдар және NC')]:
        await set_value(session, f'interface_language:{user.telegram_id}', lang)
        await subscriptions.show_subscriptions(cb, session, user, settings)
        text = cb.message.edit_text.await_args.args[0]
        assert title in text and '9 ⭐' in text and '168' in text
        assert str(settings.trial_credits) in text and str(settings.premium_credits) in text
        await subscriptions.cb_plans(cb, session, user, settings)
        assert str(settings.pro_credits) in cb.message.edit_text.await_args.args[0]


async def test_localized_topup_keeps_invoice_payload_and_amount(session, user_factory):
    from app.services.settings_service import set_value
    from app.services.payments import build_credit_invoice
    user = await user_factory(user_id=77311)
    await set_value(session, 'payments_enabled', True)
    await set_value(session, f'interface_language:{user.telegram_id}', 'en')
    cb = callback('s:buy_credits')
    state = SimpleNamespace(set_state=AsyncMock(), clear=AsyncMock())
    await subscriptions.cb_buy_credits(cb, session, state, user)
    assert 'Add NC' in cb.message.answer.await_args.args[0]
    msg = SimpleNamespace(text='10', answer=AsyncMock(), answer_invoice=AsyncMock())
    await subscriptions.on_credit_amount(msg, session, user, state)
    got = msg.answer_invoice.await_args.kwargs
    expected = build_credit_invoice(user.telegram_id, 10)
    assert got['payload'] == expected['payload'] and got['currency'] == expected['currency']
    assert got['prices'] == expected['prices'] and got['description'] == '30000 NC for AI requests'


async def test_localized_promo_does_not_change_activation(session, user_factory, settings):
    from app.database.models import PromoCode
    from app.services.settings_service import set_value
    user = await user_factory(user_id=77312)
    await set_value(session, f'interface_language:{user.telegram_id}', 'kk')
    session.add(PromoCode(code='LANGTEST', plan='premium', duration_hours=24, credits=7, max_uses=1, used_count=0, enabled=True))
    await session.commit()
    msg = SimpleNamespace(text='LANGTEST', answer=AsyncMock())
    await subscriptions.on_promo_code(msg, session, user, settings, SimpleNamespace(clear=AsyncMock()))
    assert 'Промокод іске қосылды' in msg.answer.await_args.args[0]
    assert str(settings.premium_credits + 7) in msg.answer.await_args.args[0]


async def test_support_creation_translation_and_navigation(session, user_factory):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage
    from app.handlers import support
    from app.services.settings_service import set_value
    user = await user_factory(user_id=77313)
    await set_value(session, f'interface_language:{user.telegram_id}', 'en')
    state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=user.telegram_id, user_id=user.telegram_id))
    cb = callback('t:create')
    await support.cb_create_start(cb, state, session, user)
    assert 'choose a category' in cb.message.edit_text.await_args.args[0]
    cb.message.answer.assert_not_awaited()
    category = cb.message.edit_text.await_args.kwargs['reply_markup'].inline_keyboard[0][0]
    assert 'Payment problem' in category.text and category.callback_data == 't:cat:payment'
    cb.data = category.callback_data
    await support.cb_category(cb, state)
    assert 'describe the issue' in cb.message.answer.await_args.args[0]
    msg = SimpleNamespace(text='Example issue', answer=AsyncMock())
    await support.cb_description(msg, state)
    assert 'Step 3/3' in msg.answer.await_args.args[0]
    await support.cb_attach_done(cb, state)
    assert 'Example issue' in cb.message.edit_text.await_args.args[0]
    assert 'Review your request' in cb.message.edit_text.await_args.args[0]
    await support.cb_cancel(cb, state)
    assert await state.get_state() is None
    assert '<b>Support</b>' in cb.message.edit_text.await_args.args[0]


async def test_planned_generation_is_honestly_labelled_and_reuses_menu(session, user_factory):
    from app.handlers.media import _make_handler
    from app.services.settings_service import set_value
    user = await user_factory(user_id=77314)
    await set_value(session, f'interface_language:{user.telegram_id}', 'en')
    cb = callback('m:gen_photo')
    await _make_handler('m:gen_photo')(cb, session, user)
    assert 'owner-only private beta' in cb.message.edit_text.await_args.args[0]
    cb.message.answer.assert_not_awaited()
    await set_value(session, f'interface_language:{user.telegram_id}', 'kk')
    await _make_handler('m:video')(cb, session, user)
    assert 'әлі іске асырылмаған' in cb.message.edit_text.await_args.args[0]


def test_support_ticket_translation_preserves_user_text_and_hides_notes():
    from datetime import datetime
    from app.handlers.support import _ticket_text
    ticket = SimpleNamespace(number=123, status='in_progress', category='payment',
                             created_at=datetime(2026, 1, 2, 3, 4), rating=None,
                             messages=[SimpleNamespace(author_type='user', text='Моё сообщение', attachment_kind=None),
                                       SimpleNamespace(author_type='note', text='internal secret', attachment_kind=None)])
    text = _ticket_text(ticket, 'en')
    assert 'Request №123' in text and 'In progress' in text and 'Payment problem' in text
    assert 'Моё сообщение' in text and 'internal secret' not in text
    text = _ticket_text(ticket, 'kk')
    assert 'Өтініш №123' in text and 'Қаралуда' in text and 'Моё сообщение' in text


async def test_support_ticket_actions_use_same_screen_and_keep_ownership(session, user_factory, settings):
    from app.handlers import support
    from app.services import support as support_service
    from app.services.settings_service import set_value
    owner = await user_factory(user_id=77315)
    outsider = await user_factory(user_id=77316)
    await set_value(session, f'interface_language:{owner.telegram_id}', 'en')
    ticket = await support_service.create_ticket(session, owner, 'other', 'Actual user text', settings=settings)
    cb = callback(f't:close:{ticket.number}')
    await support.cb_close(cb, session, outsider)
    assert cb.answer.await_args.kwargs['show_alert']
    cb.message.edit_text.assert_not_awaited()
    cb.answer.reset_mock()
    await support.cb_close(cb, session, owner)
    assert 'is closed' in cb.message.edit_text.await_args.args[0]
    cb.data = f't:reopen:{ticket.number}'
    await support.cb_reopen(cb, session, owner)
    assert 'Actual user text' in cb.message.edit_text.await_args.args[0]
    cb.data = f't:close:{ticket.number}'
    await support.cb_close(cb, session, owner)
    cb.data = f't:rate:{ticket.number}:5'
    await support.cb_rate(cb, session, owner)
    assert '5/5 rating' in cb.message.edit_text.await_args.args[0]
    cb.message.answer.assert_not_awaited()
