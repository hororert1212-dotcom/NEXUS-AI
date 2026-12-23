"""Планировщик фоновых задач.

Выполняет периодически (раз в минуту, если не указано иное):
- истечение подписок и уведомления за 24 ч / 3 ч / о завершении (без дублей);
- проверку бюджетов (50/80/100%);
- системные ресурсы (CPU/RAM/диск);
- задержку Telegram API;
- проверку доступности провайдеров (каждые 15 минут);
- просроченные обращения поддержки.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Optional

from sqlalchemy import select

from app.config import Settings, get_settings
from app.database.models import AlertLog, Subscription, SubStatus
from app.services import budgets as budgets_service
from app.services import notifications, support as support_service

if TYPE_CHECKING:  # pragma: no cover
    from aiogram import Bot

logger = logging.getLogger(__name__)

_last_provider_check: float = 0.0
PROVIDER_CHECK_INTERVAL_S = 15 * 60


async def _alert_recently(session, key: str, window: timedelta) -> bool:
    since = datetime.utcnow() - window
    stmt = select(AlertLog.id).where(
        AlertLog.key == key, AlertLog.sent_at >= since
    ).limit(1)
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def _record_alert(session, key: str) -> None:
    session.add(AlertLog(key=key, sent_at=datetime.utcnow()))


async def process_subscriptions(bot: "Bot", settings: Settings) -> None:
    """Истечение подписок и уведомления о сроке (идемпотентно)."""
    from app.database.session import create_session

    session = create_session()
    try:
        now = datetime.utcnow()
        # Уведомления за 24 часа и 3 часа
        stmt = select(Subscription).where(
            Subscription.status == SubStatus.ACTIVE.value,
            Subscription.expires_at > now,
        )
        for sub in (await session.execute(stmt)).scalars():
            left = sub.expires_at - now
            # Если осталось меньше трёх часов, не посылаем два уведомления подряд.
            if left <= timedelta(hours=3):
                sub.notified_24h = True
            if timedelta(hours=3) < left <= timedelta(hours=24) and not sub.notified_24h:
                sub.notified_24h = True
                try:
                    await bot.send_message(
                        sub.user_id,
                        "⏳ Ваша подписка "
                        f"{sub.plan.upper()} закончится через 24 часа "
                        f"({sub.expires_at:%d.%m %H:%M} UTC).",
                    )
                except Exception:  # noqa: BLE001
                    pass
            if left <= timedelta(hours=3) and not sub.notified_3h:
                sub.notified_3h = True
                try:
                    await bot.send_message(
                        sub.user_id,
                        "⚠️ Ваша подписка "
                        f"{sub.plan.upper()} закончится через 3 часа.",
                    )
                except Exception:  # noqa: BLE001
                    pass
        await session.commit()

        # Истечение подписок -> FREE
        from app.services import subscriptions as subs_service

        expired = await subs_service.expire_due(session, now=now)
        for sub in expired:
            if not sub.notified_expired:
                sub.notified_expired = True
                try:
                    await bot.send_message(
                        sub.user_id,
                        f"ℹ️ Подписка {sub.plan.upper()} завершена. "
                        "Вы перешли на тариф FREE.",
                    )
                except Exception:  # noqa: BLE001
                    pass
                await notifications.notify_owner(
                    bot,
                    f"Подписка {sub.plan.upper()} пользователя {sub.user_id} истекла",
                    session=session,
                    key=f"sub_expired:{sub.id}",
                    window=timedelta(days=30),
                )
        await session.commit()
    except Exception:  # noqa: BLE001
        logger.exception("Ошибка обработки подписок")
        await session.rollback()
    finally:
        await session.close()


async def process_system_alerts(bot: "Bot", settings: Settings) -> None:
    """Ресурсы и бюджеты."""
    from app.database.session import create_session
    from app.services.monitoring import process_stats

    session = create_session()
    try:
        stats = process_stats()
        checks = [
            ("cpu_high", "Загрузка CPU: {:.0f}%", stats["cpu_percent"], 90.0),
            ("ram_high", "Использование RAM: {:.0f}%", stats["ram_percent"], 90.0),
            ("disk_high", "Использование диска: {:.0f}%", stats["disk_percent"], 90.0),
        ]
        for key, fmt, value, threshold in checks:
            if value >= threshold:
                dedup = f"sys:{key}"
                if not await _alert_recently(session, dedup, timedelta(hours=6)):
                    await notifications.notify_owner(
                        bot, fmt.format(value), session=session, key=dedup,
                        window=timedelta(hours=6),
                    )
                    await _record_alert(session, dedup)
        await session.commit()

        # Бюджеты
        await budgets_service.check_budget_alerts(session, bot, settings)

        # Просроченные обращения
        stale = await support_service.stale_tickets(session, settings)
        for ticket in stale:
            dedup = f"ticket_stale:{ticket.id}"
            if not await _alert_recently(session, dedup, timedelta(hours=12)):
                await notifications.notify_owner(
                    bot,
                    f"🎫 Заявка №{ticket.number} без ответа "
                    f"больше {settings.support_stale_hours} ч!",
                    session=session,
                    key=dedup,
                    window=timedelta(hours=12),
                )
                await _record_alert(session, dedup)
        await session.commit()
    except Exception:  # noqa: BLE001
        logger.exception("Ошибка системных уведомлений")
        await session.rollback()
    finally:
        await session.close()


async def ping_telegram(bot: "Bot") -> None:
    """Измеряет задержку Telegram API."""
    from app.services.monitoring import set_telegram_latency

    start = time.perf_counter()
    try:
        await bot.get_me()
        set_telegram_latency(round((time.perf_counter() - start) * 1000, 1))
    except Exception:  # noqa: BLE001
        set_telegram_latency(None)


async def check_providers(bot: "Bot", settings: Settings) -> None:
    """Проверка подключений провайдеров (реальный запрос /models)."""
    global _last_provider_check
    now = time.monotonic()
    if now - _last_provider_check < PROVIDER_CHECK_INTERVAL_S:
        return
    _last_provider_check = now

    from app.ai import registry
    from app.database.session import create_session

    session = create_session()
    try:
        results = await registry.healthcheck_all(session, settings)
        await session.commit()
        for name, status, error in results:
            if status == "error":
                dedup = f"provider_down:{name}"
                if not await _alert_recently(session, dedup, timedelta(hours=6)):
                    await notifications.notify_owner(
                        bot,
                        f"🔴 Провайдер {name} недоступен: {error}",
                        session=session,
                        key=dedup,
                        window=timedelta(hours=6),
                    )
                    await _record_alert(session, dedup)
                    await session.commit()
    except Exception:  # noqa: BLE001
        logger.exception("Ошибка проверки провайдеров")
        await session.rollback()
    finally:
        await session.close()


async def scheduler_loop(bot: "Bot", settings: Settings) -> None:
    """Главный цикл планировщика."""
    logger.info("Планировщик запущен")
    tick = 0
    while True:
        try:
            try:
                from app.database.session import create_session
                from app.services.group_archive import prune, prune_context
                async with create_session() as archive_session:
                    await prune(archive_session)
                    await prune_context(archive_session)
                    await archive_session.commit()
            except Exception:
                logger.exception("Не удалось очистить истёкшую историю групп")
            await process_subscriptions(bot, settings)
            await process_system_alerts(bot, settings)
            if tick % 5 == 0:
                await ping_telegram(bot)
            if tick % 15 == 0:
                await check_providers(bot, settings)
        except asyncio.CancelledError:
            logger.info("Планировщик остановлен")
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка цикла планировщика")
        tick += 1
        await asyncio.sleep(60)


def start_scheduler(bot: "Bot", settings: Optional[Settings] = None) -> asyncio.Task:
    """Запускает фоновую задачу планировщика."""
    settings = settings or get_settings()
    return asyncio.create_task(
        scheduler_loop(bot, settings), name="nexus-scheduler"
    )
