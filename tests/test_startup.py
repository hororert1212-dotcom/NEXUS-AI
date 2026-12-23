"""Регрессионные тесты старта приложения.

Баг 19.12.2026: при реальном запуске (`bash scripts/run.sh`) бот падал с

    TypeError: on_startup() missing 1 required positional argument: 'settings'

Причина: aiogram вызывает обработчик старта с теми данными, которые
`run_polling` передал в `Dispatcher.start_polling` (workflow-данные),
а `settings` туда не передавался. Прежние 52 теста баг не поймали,
потому что ни один не запускал реальный startup-контур.

Цепочка покрыта двумя тестами:
  1. run_polling ──(settings=)──▶ Dispatcher.start_polling   [проводка]
  2. start_polling ──(workflow)──▶ реальный on_startup       [доставка]

Примечание: второй вызов `create_app` в одном процессе невозможен
(модульные роутеры уже привязаны к первому root) — поэтому тесты
строят Dispatcher без роутеров, а проводку проверяют через заглушку.
"""

from __future__ import annotations

import asyncio

from aiogram import Bot, Dispatcher

from app import main as app_main


async def test_run_polling_passes_settings_to_start_polling(monkeypatch, settings):
    """run_polling обязан передавать settings= в Dispatcher.start_polling.

    Именно этот kwargs aiogram доставляет в on_startup как обязательный
    аргумент; без него — TypeError при каждом запуске бота.
    """
    captured: dict = {}

    class _StubDispatcher:
        """Минимальный диспетчер: только то, что нужно run_polling."""

        def resolve_used_update_types(self) -> list:
            return []

        def get(self, key, default=None):
            return None

        async def start_polling(self, *bots, **kwargs) -> None:
            captured.update(kwargs)

    bot = Bot(token=settings.bot_token)
    monkeypatch.setattr(
        app_main, "create_app", lambda s=None: (bot, _StubDispatcher())
    )

    await app_main.run_polling()

    assert "settings" in captured, (
        "run_polling не передал settings в start_polling — "
        "on_startup() упадёт с 'missing 1 required positional argument'"
    )
    assert captured["settings"] is settings


async def test_startup_receives_settings_end_to_end(monkeypatch, settings, db):
    """Сквозной тест: реальный start_polling → реальный aiogram → реальный on_startup.

    Проверяет доставку settings до обработчика старта ровно так же,
    как это делает продакшен-контур. Сеть отключена: long-polling
    подменён, уведомления и планировщик замоканы — реальных запросов
    в Telegram не выполняется.
    """
    notified: dict = {}

    async def fake_notify_owner(bot, text, **kwargs):
        notified["text"] = text
        notified["reply_markup"] = kwargs.get("reply_markup")
        return True

    async def _forever():
        await asyncio.Event().wait()

    sched_task = asyncio.create_task(_forever())

    monkeypatch.setattr("app.services.notifications.notify_owner", fake_notify_owner)
    monkeypatch.setattr(
        "app.services.scheduler.start_scheduler",
        lambda bot, settings=None: sched_task,
    )

    bot = Bot(token=settings.bot_token)
    dispatcher = Dispatcher()
    dispatcher.startup.register(app_main.on_startup)
    dispatcher.shutdown.register(app_main.on_shutdown)

    # Цикл long-polling в тестах не крутим: сеть запрещена
    async def fake_polling(self, **kwargs) -> None:
        return None

    monkeypatch.setattr(Dispatcher, "_polling", fake_polling)

    await asyncio.wait_for(
        dispatcher.start_polling(
            bot,
            allowed_updates=[],
            handle_signals=False,
            close_bot_session=False,
            settings=settings,
        ),
        timeout=15,
    )

    assert "NEXUS AI" in notified.get("text", ""), (
        "on_startup не выполнился (уведомление владельцу не отправлено) — "
        "settings не доставлен в обработчик старта"
    )
    button = notified["reply_markup"].inline_keyboard[0][0]
    assert button.text == "🏠 Открыть меню"
    assert button.callback_data == "m:startup_menu"


async def test_startup_menu_reuses_notification(monkeypatch):
    from app.handlers import start

    calls = []

    async def fake_show_menu(event, session, user, settings, *, edit=True):
        calls.append((event, session, user, settings, edit))

    monkeypatch.setattr(start, "show_menu", fake_show_menu)
    await start.cb_startup_menu("callback", "session", "user", "settings")
    assert calls == [("callback", "session", "user", "settings", True)]


async def test_owner_notification_passes_keyboard(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.services import notifications

    bot = SimpleNamespace(send_message=AsyncMock())
    monkeypatch.setattr(notifications, "get_settings", lambda: SimpleNamespace(notify_target=42))
    keyboard = object()
    assert await notifications.notify_owner(bot, "тест", reply_markup=keyboard)
    bot.send_message.assert_awaited_once_with(42, "тест", parse_mode=None, reply_markup=keyboard)
