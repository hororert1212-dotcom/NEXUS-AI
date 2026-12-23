"""Статистика отличает регистрацию от последней активности."""
from datetime import datetime, timedelta
from app.services.monitoring import user_stats


async def test_new_today_uses_creation_not_activity(session, user_factory):
    now = datetime.utcnow()
    old_active = await user_factory(user_id=18301)
    old_active.created_at = now - timedelta(days=3)
    old_active.last_active_at = now
    new_inactive = await user_factory(user_id=18302)
    new_inactive.created_at = now
    new_inactive.last_active_at = now - timedelta(days=1)
    await session.flush()
    stats = await user_stats(session)
    assert stats['total'] == 2
    assert stats['new_today'] == 1
    assert stats['active_5m'] == 1
