"""Точка входа приложения NEXUS AI: сборка бота, роутеров, планировщика."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Optional

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.config import Settings, get_settings
from app.core.logging import setup_logging
from app.database.seed import seed_database
from app.database.session import create_session, dispose_db, init_db

logger = logging.getLogger(__name__)


async def on_startup(bot: Bot, settings: Settings, dispatcher: Dispatcher) -> None:
    """Действия при старте: БД, сидирование, планировщик, уведомление."""
    # Создаём папку данных
    os.makedirs("data", exist_ok=True)

    await init_db()
    async with create_session() as session:
        await seed_database(session, settings)
        from app.services import polza_only
        await polza_only.apply(session, settings)
        try:
            await asyncio.wait_for(polza_only.refresh_catalog(session, settings), timeout=45)
        except Exception:
            await session.rollback()
            logger.warning("Каталог Polza не обновлён; повторим при следующем запуске")

    from app.services.welcome_bonus import grant_existing
    granted = await grant_existing(create_session)
    logger.info("Приветственный бонус начислен пользователям: %s", granted)

    # Таймер действует только для новых исходящих сообщений.
    from app.services.message_cleanup import manager as cleanup_manager
    await cleanup_manager.start(bot)

    # Уведомление владельцу: запуск / перезапуск
    from app.services import notifications
    from app.services.settings_service import get_raw, payments_enabled

    async with create_session() as session:
        startup_seen = await get_raw(session, "startup_seen")
        text = (
            "🔁 NEXUS AI перезапущен"
            if startup_seen
            else "🚀 NEXUS AI запущен"
        )
        text += (
            f"\nВерсия: прототип этапа 1"
            f"\nAI-ключи: {'настроены' if settings.is_configured else 'НЕ настроены'}"
            f"\nПлатежи: {'включены' if await payments_enabled(session) else 'выключены'}"
        )
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🏠 Открыть меню", callback_data="m:startup_menu")
        ]])
        await notifications.notify_owner(bot, text, session=session, reply_markup=keyboard)

        from app.services.settings_service import set_value

        await set_value(session, "startup_seen", "true")
        await session.commit()

    # Очередь генераций
    from app.services.queue import task_queue

    await task_queue.start()

    # Планировщик
    from app.services.scheduler import start_scheduler

    dispatcher["scheduler_task"] = start_scheduler(bot, settings)
    logger.info("Планировщик и очередь запущены")


async def on_shutdown(bot: Bot, dispatcher: Dispatcher) -> None:
    """Корректное завершение."""
    task: Optional[asyncio.Task] = dispatcher.get("scheduler_task")
    if task is not None:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
    from app.services.queue import task_queue

    await task_queue.stop()
    from app.services.message_cleanup import manager as cleanup_manager
    await cleanup_manager.stop()
    from app.ai import registry

    registry.clear_adapters()
    await dispose_db()
    await bot.session.close()
    logger.info("NEXUS AI остановлен")


def create_app(settings: Optional[Settings] = None) -> tuple[Bot, Dispatcher]:
    """Создаёт Bot и Dispatcher со всеми роутерами и middleware."""
    settings = settings or get_settings()
    setup_logging(settings.log_level)

    if not settings.bot_token or "PUT_YOUR" in settings.bot_token:
        raise RuntimeError(
            "BOT_TOKEN не задан. Получите токен у @BotFather и заполните .env "
            "(см. README.md)."
        )

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=None),
    )
    from app.services.message_cleanup import manager as cleanup_manager
    bot.session.middleware(cleanup_manager.middleware)
    dispatcher = Dispatcher(storage=MemoryStorage())

    # Middleware: сессия БД, регистрация, права, блокировки
    from app.middlewares import AuthMiddleware, ThrottleMiddleware

    auth = AuthMiddleware()
    dispatcher.message.middleware(auth)
    dispatcher.callback_query.middleware(auth)
    dispatcher.pre_checkout_query.middleware(auth)
    dispatcher.message.middleware(
        ThrottleMiddleware(per_minute=settings.rate_limit_per_minute)
    )

    # Роутеры
    from app.handlers import setup_routers

    dispatcher.include_router(setup_routers())

    dispatcher.startup.register(on_startup)
    dispatcher.shutdown.register(on_shutdown)
    return bot, dispatcher


async def run_polling() -> None:
    """Запуск в режиме long polling (основной режим прототипа)."""
    settings = get_settings()
    bot, dispatcher = create_app(settings)
    logger.info("NEXUS AI запускается в режиме polling…")
    try:
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
            settings=settings,
        )
    finally:
        await on_shutdown(bot, dispatcher)


def main() -> None:
    """Синхронная точка входа (python main.py)."""
    asyncio.run(run_polling())
