from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.handlers import image_generation as ui


def cb(data):
    return SimpleNamespace(data=data, answer=AsyncMock(), message=SimpleNamespace(answer=AsyncMock()))


async def test_confirmation_is_single_use_and_does_not_leak_prompt(monkeypatch):
    user = SimpleNamespace(telegram_id=12)
    monkeypatch.setattr(ui, '_owner_private', lambda *_: True)
    message = SimpleNamespace(text='/image кот', answer=AsyncMock())
    session = SimpleNamespace(get=AsyncMock(return_value=None))
    from app.services import display_currency
    monkeypatch.setattr(display_currency, 'format_balance', AsyncMock(return_value='1 NC'))
    await ui.image_command(message, session, user, None)
    token = ui._pending[user.telegram_id][0]
    monkeypatch.setattr(ui.polza_image, 'start', AsyncMock(return_value=('processing', None)))
    callback = cb('ig:start:' + token)
    await ui.image_start(callback, session, user, None)
    await ui.image_start(callback, session, user, None)
    ui.polza_image.start.assert_awaited_once()
    assert ui.polza_image.start.await_args.args[3] == 'кот'
    assert 'уже использовано' in callback.answer.await_args.args[0]
    assert 'кот' not in callback.message.answer.await_args.args[0]


async def test_cancel_invalidates_confirmation(monkeypatch):
    user = SimpleNamespace(telegram_id=13)
    monkeypatch.setattr(ui, '_owner_private', lambda *_: True)
    ui._pending[user.telegram_id] = ('abc', 999999999999, 'кот')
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
