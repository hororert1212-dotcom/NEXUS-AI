"""Уведомления о подписках не должны дублироваться после простоя."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import scheduler, subscriptions


@pytest.mark.asyncio
@pytest.mark.parametrize('hours,expected', [(2, '3 часа'), (12, '24 часа'), (30, None)])
async def test_subscription_reminder_only_one_after_downtime(monkeypatch, hours, expected):
    sub = SimpleNamespace(user_id=42, plan='pro', expires_at=datetime.utcnow() + timedelta(hours=hours),
                          notified_24h=False, notified_3h=False)
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(scalars=lambda: [sub])),
                              commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr('app.database.session.create_session', lambda: session)
    monkeypatch.setattr(subscriptions, 'expire_due', AsyncMock(return_value=[]))
    bot = SimpleNamespace(send_message=AsyncMock())
    await scheduler.process_subscriptions(bot, SimpleNamespace())
    assert bot.send_message.await_count == (1 if expected else 0)
    if expected:
        assert expected in bot.send_message.await_args.args[1]
    if hours == 2:
        assert sub.notified_24h and sub.notified_3h
    await scheduler.process_subscriptions(bot, SimpleNamespace())
    assert bot.send_message.await_count == (1 if expected else 0)
