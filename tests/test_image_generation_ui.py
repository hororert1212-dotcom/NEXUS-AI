from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.handlers import image_generation as ui


def cb(data):
    return SimpleNamespace(data=data, answer=AsyncMock(), message=SimpleNamespace(answer=AsyncMock(), answer_photo=AsyncMock(), bot=object(), chat=SimpleNamespace(id=12)))


async def test_confirmation_is_single_use_and_does_not_leak_prompt(monkeypatch):
    user = SimpleNamespace(telegram_id=12)
    monkeypatch.setattr(ui, '_owner_private', lambda *_: True)
    message = SimpleNamespace(text='/image кот', answer=AsyncMock())
    session = SimpleNamespace(get=AsyncMock(return_value=None))
    from app.services import display_currency
    monkeypatch.setattr(display_currency, 'format_balance', AsyncMock(return_value='1 NC'))
    await ui.image_command(message, session, user, None)
    token = ui._pending[user.telegram_id][0]
    selected = cb('ig:model:' + token + ':z')
    await ui.image_model(selected, session, user, None)
    token = ui._pending[user.telegram_id][0]
    monkeypatch.setattr(ui.polza_image, 'start', AsyncMock(return_value=('processing', None)))
    monkeypatch.setattr(ui, 'start_tracking', lambda *args: None)
    callback = cb('ig:start:' + token)
    await ui.image_start(callback, session, user, None)
    await ui.image_start(callback, session, user, None)
    ui.polza_image.start.assert_awaited_once()
    assert ui.polza_image.start.await_args.args[3] == 'кот'
    assert ui.polza_image.start.await_args.kwargs['model_key'] == 'z'
    assert 'уже использовано' in callback.answer.await_args.args[0]
    assert 'кот' not in callback.message.answer.await_args.args[0]


async def test_cancel_invalidates_confirmation(monkeypatch):
    user = SimpleNamespace(telegram_id=13)
    monkeypatch.setattr(ui, '_owner_private', lambda *_: True)
    ui._pending[user.telegram_id] = ('abc', 999999999999, 'кот', None)
    await ui.image_cancel(cb('ig:cancel:abc'), user, None)
    assert user.telegram_id not in ui._pending
    start = AsyncMock()
    monkeypatch.setattr(ui.polza_image, 'start', start)
    await ui.image_start(cb('ig:start:abc'), None, user, None)
    start.assert_not_awaited()


async def test_nonowner_cannot_submit_or_poll(monkeypatch):
    user = SimpleNamespace(telegram_id=14)
    monkeypatch.setattr(ui, '_owner_private', lambda *_: False)
    start, check = AsyncMock(), AsyncMock()
    monkeypatch.setattr(ui.polza_image, 'start', start)
    monkeypatch.setattr(ui.polza_image, 'check', check)
    await ui.image_start(cb('ig:start:abc'), None, user, None)
    await ui.image_status(cb('ig:status:' + 'a' * 32), None, user, None)
    start.assert_not_awaited()
    check.assert_not_awaited()


async def test_sends_photo_and_actual_charge_in_selected_currency(session, user_factory, monkeypatch):
    from decimal import Decimal
    from app.services import display_currency
    user = await user_factory(user_id=92110)
    from app.services.settings_service import set_value
    await set_value(session, f'display_currency:{user.telegram_id}', 'RUB')
    job = SimpleNamespace(status='settled', actual_nc=Decimal('3000'), reserved_nc=Decimal('4000'), provider_id='gen_123')
    message = SimpleNamespace(answer_photo=AsyncMock(), answer=AsyncMock())
    await ui.show_result(message, session, user.telegram_id, 'a' * 32, 'completed',
                         'https://storage.polza.ai/result.png', job)
    message.answer_photo.assert_awaited_once()
    message.answer.assert_not_awaited()
    kwargs = message.answer_photo.await_args.kwargs
    assert kwargs['photo'] == 'https://storage.polza.ai/result.png'
    assert 'Списано:' in kwargs['caption'] and '₽' in kwargs['caption'] and '3000 NC' in kwargs['caption']
    assert 'Удержан резерв' not in kwargs['caption']


async def test_photo_error_sends_link_and_cost_without_new_generation(session, user_factory, monkeypatch):
    from decimal import Decimal
    user = await user_factory(user_id=92111)
    job = SimpleNamespace(status='settled', actual_nc=Decimal('20'), reserved_nc=Decimal('50'), provider_id='gen_123')
    message = SimpleNamespace(answer_photo=AsyncMock(side_effect=RuntimeError('telegram')), answer=AsyncMock())
    generate = AsyncMock()
    monkeypatch.setattr(ui.polza_image, 'start', generate)
    await ui.show_result(message, session, user.telegram_id, 'b' * 32, 'completed',
                         'https://storage.polza.ai/result.png?a=1&b=2', job)
    assert 'Списано:' in message.answer.await_args.args[0]
    assert 'Открыть изображение' in message.answer.await_args.args[0]
    assert '&amp;' in message.answer.await_args.args[0]
    generate.assert_not_awaited()


async def test_unknown_cost_distinguished_from_reserve(session, user_factory):
    from decimal import Decimal
    user = await user_factory(user_id=92112)
    job = SimpleNamespace(status='review', actual_nc=None, reserved_nc=Decimal('500'), provider_id='gen_123')
    message = SimpleNamespace(answer_photo=AsyncMock(), answer=AsyncMock())
    await ui.show_result(message, session, user.telegram_id, 'c' * 32, 'review',
                         'https://storage.polza.ai/result.png', job)
    caption = message.answer_photo.await_args.kwargs['caption']
    assert 'Удержан резерв' in caption and 'не итоговая стоимость' in caption
    assert 'Итоговая стоимость пока неизвестна' in caption and 'Списано:' not in caption


async def test_auto_poll_sends_one_photo_with_actual_charge(db, user_factory, settings, monkeypatch):
    import asyncio
    from decimal import Decimal
    from app.database.session import create_session
    from app.services import media_billing
    user = await user_factory(user_id=92113, credits='100')
    job_id = 'd' * 32
    async with create_session() as session:
        await media_billing.reserve(session, job_id=job_id, user_id=user.telegram_id, kind='image', amount=Decimal('40'))
        await media_billing.mark_dispatching(session, job_id)
        await media_billing.mark_processing(session, job_id, 'gen_123')
        await session.commit()
    async def check(session, user_id, settings, requested):
        assert requested == job_id
        await media_billing.settle(session, job_id, Decimal('7'))
        await session.commit()
        return 'completed', 'https://storage.polza.ai/result.png'
    monkeypatch.setattr(ui.polza_image, 'check', AsyncMock(side_effect=check))
    monkeypatch.setattr(ui, 'POLL_INTERVAL', 0.001)
    bot = SimpleNamespace(send_message=AsyncMock(), send_photo=AsyncMock())
    ui.start_tracking(bot, user.telegram_id, user.telegram_id, settings, job_id)
    task = ui._tracking[job_id].task
    await asyncio.wait_for(task, timeout=3)
    bot.send_photo.assert_awaited_once()
    assert 'Списано:' in bot.send_photo.await_args.kwargs['caption']
    assert '7.000 NC' in bot.send_photo.await_args.kwargs['caption']
    assert job_id not in ui._tracking


async def test_manual_status_during_auto_poll_avoids_duplicate(session, user_factory, settings, monkeypatch):
    import asyncio
    from decimal import Decimal
    from app.services import media_billing
    user = await user_factory(user_id=settings.owner_id, credits='100')
    job_id = 'e' * 32
    await media_billing.reserve(session, job_id=job_id, user_id=user.telegram_id, kind='image', amount=Decimal('40'))
    await media_billing.mark_dispatching(session, job_id)
    await media_billing.mark_processing(session, job_id, 'gen_123')
    await session.commit()
    async def check(s, user_id, settings, requested):
        await media_billing.settle(s, job_id, Decimal('7'))
        await s.commit()
        return 'completed', 'https://storage.polza.ai/result.png'
    monkeypatch.setattr(ui.polza_image, 'check', AsyncMock(side_effect=check))
    monkeypatch.setattr(ui, '_owner_private', lambda *_: True)
    monkeypatch.setattr(ui, 'POLL_INTERVAL', 2)
    bot = SimpleNamespace(send_message=AsyncMock(), send_photo=AsyncMock())
    ui.start_tracking(bot, user.telegram_id, user.telegram_id, settings, job_id)
    task = ui._tracking[job_id].task
    callback = cb('ig:status:' + job_id)
    await ui.image_status(callback, session, user, settings)
    await asyncio.wait_for(task, 3)
    callback.message.answer_photo.assert_awaited_once()
    bot.send_photo.assert_not_awaited()
    assert ui.polza_image.check.await_count == 1


async def test_review_amount_is_not_presented_as_final_charge(session, user_factory):
    from decimal import Decimal
    user = await user_factory(user_id=92114)
    job = SimpleNamespace(status='review', actual_nc=Decimal('600'), reserved_nc=Decimal('500'), provider_id='gen_123')
    message = SimpleNamespace(answer_photo=AsyncMock(), answer=AsyncMock())
    await ui.show_result(message, session, user.telegram_id, 'f' * 32, 'review', None, job)
    text = message.answer.await_args.args[0]
    assert 'Удержан резерв' in text and 'Расчёт по данным провайдера' in text
    assert 'итоговое списание требует сверки' in text and 'Списано:' not in text


async def test_choose_each_model_with_separate_confirmation_and_no_substitution(monkeypatch):
    from app.services import display_currency
    user = SimpleNamespace(telegram_id=31)
    monkeypatch.setattr(ui, '_owner_private', lambda *_: True)
    monkeypatch.setattr(display_currency, 'format_balance', AsyncMock(side_effect=lambda s, u, amount: f'{amount} NC'))
    session = SimpleNamespace(get=AsyncMock(return_value=None))
    message = SimpleNamespace(text='/image кот', answer=AsyncMock())
    start = AsyncMock(return_value=('processing', None))
    monkeypatch.setattr(ui.polza_image, 'start', start)
    monkeypatch.setattr(ui, 'start_tracking', lambda *args: None)
    await ui.image_command(message, session, user, None)
    markup = message.answer.await_args.kwargs['reply_markup']
    buttons = [button for row in markup.inline_keyboard for button in row]
    assert 'FLUX' in buttons[0].text and 'меньше резерв' in buttons[0].text
    assert 'Z-Image' in buttons[1].text and 'Seedream' in buttons[2].text
    text = message.answer.await_args.args[0]
    assert '3162.651 NC' in text and '6777.109 NC' in text
    token = ui._pending[user.telegram_id][0]
    initial = cb('ig:start:' + token)
    await ui.image_start(initial, session, user, None)
    start.assert_not_awaited()
    selected = cb('ig:model:' + token + ':seed')
    await ui.image_model(selected, session, user, None)
    confirmed = ui._pending[user.telegram_id][0]
    assert confirmed != token
    assert 'Seedream' in selected.message.answer.await_args.args[0]
    changed = cb('ig:model:' + token + ':z')
    await ui.image_model(changed, session, user, None)
    assert ui._pending[user.telegram_id][3] == 'seed'
    assert 'истёк' in changed.answer.await_args.args[0]
    await ui.image_start(cb('ig:start:' + confirmed), session, user, None)
    start.assert_awaited_once()
    assert start.await_args.kwargs['model_key'] == 'seed'


async def test_full_catalog_pagination_selection_and_one_shot_quote(monkeypatch):
    from decimal import Decimal
    from app.services import display_currency
    user = SimpleNamespace(telegram_id=32)
    monkeypatch.setattr(ui, '_owner_private', lambda *_: True)
    monkeypatch.setattr(display_currency, 'format_balance', AsyncMock(side_effect=lambda s, u, amount: f'{amount} NC'))
    session = SimpleNamespace(get=AsyncMock(return_value=None))
    message = SimpleNamespace(text='/image кот', answer=AsyncMock())
    await ui.image_command(message, session, user, None)
    token = ui._pending[user.telegram_id][0]
    quote = ui.polza_image.ImageModel('fake/new-model', 'New model', 'testprovider', Decimal('2'), dynamic=True)
    entries = [ui.polza_image.CatalogEntry(f'fake/model-{i}', f'Model {i}', Decimal(i+1), False,
                                           quote if i == 7 else None) for i in range(8)]
    fetch = AsyncMock(return_value=entries)
    monkeypatch.setattr(ui.polza_image, 'fetch_image_catalog', fetch)
    catalog = cb(f'ig:catalog:{token}:0')
    catalog.message.edit_text = AsyncMock()
    await ui.image_catalog(catalog, session, user, None)
    assert 'всего 8' in catalog.message.edit_text.await_args.args[0]
    assert 'пока не подключена' in catalog.message.edit_text.await_args.args[0]
    next_page = cb(f'ig:catalog:{token}:1')
    next_page.message.edit_text = AsyncMock()
    await ui.image_catalog(next_page, session, user, None)
    fetch.assert_awaited_once()
    assert 'Model 7' in next_page.message.edit_text.await_args.args[0]
    unavailable = cb(f'ig:unavailable:{token}:0')
    await ui.image_catalog_pick(unavailable, session, user, None)
    assert unavailable.answer.await_args.kwargs['show_alert']
    pick = cb(f'ig:pick:{token}:7')
    await ui.image_catalog_pick(pick, session, user, None)
    confirm_token = ui._pending[user.telegram_id][0]
    assert confirm_token != token
    start = AsyncMock(return_value=('processing', None))
    monkeypatch.setattr(ui.polza_image, 'start', start)
    monkeypatch.setattr(ui, 'start_tracking', lambda *args: None)
    await ui.image_start(cb('ig:start:' + confirm_token), session, user, None)
    start.assert_awaited_once()
    assert start.await_args.kwargs['quoted_model'] is quote
    await ui.image_start(cb('ig:start:' + confirm_token), session, user, None)
    start.assert_awaited_once()


async def test_catalog_fetch_error_does_not_start_paid_request(monkeypatch):
    from app.services import display_currency
    user = SimpleNamespace(telegram_id=33)
    monkeypatch.setattr(ui, '_owner_private', lambda *_: True)
    monkeypatch.setattr(display_currency, 'format_balance', AsyncMock(return_value='1 NC'))
    session = SimpleNamespace()
    await ui.image_command(SimpleNamespace(text='/image кот', answer=AsyncMock()), session, user, None)
    token = ui._pending[user.telegram_id][0]
    monkeypatch.setattr(ui.polza_image, 'fetch_image_catalog', AsyncMock(side_effect=ui.polza_image.ImageError('Ошибка')))
    start = AsyncMock()
    monkeypatch.setattr(ui.polza_image, 'start', start)
    callback = cb(f'ig:catalog:{token}:0')
    await ui.image_catalog(callback, session, user, None)
    assert 'Ошибка' in callback.message.answer.await_args.args[0]
    start.assert_not_awaited()


async def test_owner_confirms_reconciliation_once(session, user_factory, settings, monkeypatch):
    from decimal import Decimal
    from app.services import media_billing
    user = await user_factory(user_id=settings.owner_id, credits='100')
    uid = user.telegram_id
    job_id = '1' * 32
    await media_billing.reserve(session, job_id=job_id, user_id=uid, kind='image', amount=Decimal('20'))
    await media_billing.mark_dispatching(session, job_id)
    await media_billing.mark_review(session, job_id)
    await session.commit()
    monkeypatch.setattr(ui, '_owner_private', lambda *_: True)
    message = SimpleNamespace(text='/image_reconcile ' + job_id, answer=AsyncMock())
    await ui.image_reconcile(message, session, user, settings)
    assert 'нет ни задания, ни расходов' in message.answer.await_args.args[0]
    token = ui._reconcile_pending[uid][0]
    callback = cb('ig:reconcile:' + token)
    await ui.image_reconcile_confirm(callback, session, user, settings)
    await ui.image_reconcile_confirm(callback, session, user, settings)
    await session.refresh(user)
    assert user.credits == 100
    assert 'уже использовано' in callback.answer.await_args.args[0]


async def test_nonowner_cannot_reconcile(session, user_factory, settings, monkeypatch):
    from decimal import Decimal
    from app.services import media_billing
    owner = await user_factory(user_id=settings.owner_id, credits='100')
    uid = owner.telegram_id
    job_id = '2' * 32
    await media_billing.reserve(session, job_id=job_id, user_id=uid, kind='image', amount=Decimal('20'))
    await media_billing.mark_dispatching(session, job_id)
    await media_billing.mark_review(session, job_id)
    await session.commit()
    monkeypatch.setattr(ui, '_owner_private', lambda *_: False)
    ui._reconcile_pending[uid] = ('test', 999999999999, job_id)
    callback = cb('ig:reconcile:test')
    await ui.image_reconcile_confirm(callback, session, owner, settings)
    await session.refresh(owner)
    assert owner.credits == 80
    ui._reconcile_pending.pop(uid, None)
