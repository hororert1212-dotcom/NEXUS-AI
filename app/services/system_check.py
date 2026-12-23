"""Безопасная диагностика и обновление каталога, без платных AI-запросов."""
from __future__ import annotations

import asyncio
from datetime import datetime
from html import escape

from sqlalchemy import select, text

from app.ai import registry
from app.ai.polza_catalog import CatalogError, fetch_catalog, fetch_popularity, save_popularity, sync_catalog
from app.database.models import Provider, ProviderStatus
from app.services import monitoring
from app.services.queue import task_queue
from app.services.settings_service import payments_enabled


async def run_check(session, settings, bot, actor_id: int) -> str:
    """Проверяет только перечисленные ниже компоненты, не трогая платежи и балансы."""
    lines = ['🩺 <b>Проверка систем и обновление реестров</b>']
    try:
        await session.execute(text('SELECT 1'))
    except Exception:
        await session.rollback()
        return '\n'.join(lines + ['❌ База данных недоступна. Остальные проверки и обновление не выполнялись.'])
    lines.append('✅ База данных: запрос выполнен')

    try:
        await asyncio.wait_for(bot.get_me(), timeout=12)
        lines.append('✅ Telegram API: отвечает на getMe')
    except Exception:
        lines.append('❌ Telegram API: не удалось выполнить getMe')

    try:
        stats = monitoring.process_stats()
        lines.append(f"ℹ️ Ресурсы: RAM {stats['ram_percent']:.1f}% · диск {stats['disk_percent']:.1f}%")
    except Exception:
        lines.append('⚠️ Ресурсы: нет данных')
    try:
        queue = task_queue.stats()
        lines.append(f"ℹ️ Очередь: ожидают {queue['queue_size']}, активных {queue['active']}; очередь к генерациям пока не подключена, задачи не проверялись")
    except Exception:
        lines.append('⚠️ Очередь: не удалось получить состояние')
    try:
        enabled = await payments_enabled(session)
        lines.append(f"ℹ️ Платежи: {'включены' if enabled else 'выключены'} в настройках; покупка не проверялась")
    except Exception:
        await session.rollback()
        lines.append('⚠️ Платежи: не удалось прочитать настройки; покупка не проверялась')

    providers = list((await session.execute(select(Provider).order_by(Provider.priority, Provider.id))).scalars())
    enabled_providers = [provider for provider in providers if provider.enabled]
    disabled_count = len(providers) - len(enabled_providers)
    semaphore = asyncio.Semaphore(6)

    async def check_provider(provider):
        if not registry.is_configured(provider, settings):
            return provider, 'unconfigured'
        async with semaphore:
            try:
                if provider.name == 'polza':
                    from urllib.parse import urlsplit
                    url = urlsplit(provider.base_url)
                    if url.scheme != 'https' or url.hostname != 'polza.ai' or url.port not in (None, 443) or url.username or url.password:
                        return provider, 'error'
                adapter = registry.get_adapter(provider, settings)
                health = await asyncio.wait_for(adapter.healthcheck(), timeout=12)
                return provider, 'ok' if health.ok else 'error'
            except Exception:
                return provider, 'error'

    # Соединения проверяются параллельно, но ORM-сессия используется только после gather.
    results = await asyncio.gather(*(check_provider(provider) for provider in enabled_providers))
    counts = {'ok': 0, 'error': 0, 'unconfigured': 0}
    for provider, status in results:
        counts[status] += 1
        provider.last_check_at = datetime.utcnow()
        provider.status = {'ok': ProviderStatus.OK.value, 'error': ProviderStatus.ERROR.value,
                           'unconfigured': ProviderStatus.UNCONFIGURED.value}[status]
        provider.last_error = None if status == 'ok' else ('ключ не задан' if status == 'unconfigured' else 'проверка подключения не удалась')
    await session.commit()
    lines.append(f"\n🔌 Подключения: успешно {counts['ok']}, ошибка {counts['error']}, ключ не задан {counts['unconfigured']}, выключены {disabled_count} (не проверялись).")
    labels = {'ok': '✅ отвечает', 'error': '❌ ошибка или таймаут', 'unconfigured': '⚪ ключ не задан'}
    for provider, status in results[:20]:
        # Не выводим детали ответа API: они могут содержать секреты или произвольный HTML.
        lines.append(f"• {escape(provider.display_name[:100])}: {labels[status]}")
    if len(results) > 20:
        lines.append(f"• Остальные проверенные подключения: {len(results) - 20} (см. реестр API).")
    if not results:
        lines.append('• Нет включённых подключений.')

    polza = next((provider for provider in providers if provider.name == 'polza'), None)
    if polza is None or not polza.enabled or not registry.is_configured(polza, settings):
        lines.append('\n⚪ Каталог Polza не обновлён: провайдер отключён или ключ не настроен.')
    else:
        try:
            catalog = await fetch_catalog(registry.resolve_key(polza, settings) or '')
        except CatalogError:
            lines.append('\n❌ Каталог Polza не обновлён: не удалось получить список моделей.')
        else:
            try:
                popularity = await fetch_popularity()
            except CatalogError:
                popularity = None
            try:
                added, updated, skipped = await sync_catalog(session, polza, catalog, actor_id)
                if popularity is not None:
                    await save_popularity(session, popularity, actor_id)
                await session.commit()
            except Exception:
                await session.rollback()
                lines.append('\n❌ Каталог Polza не сохранён: изменения каталога отменены.')
            else:
                lines.append(f"\n✅ Каталог Polza: добавлено {len(added)}, обновлено {len(updated)}, пропущено {len(skipped)}.")
                if popularity is None:
                    lines.append('⚠️ Рейтинг популярности не обновлён; предыдущий сохранён, если был.')
                else:
                    lines.append('✅ Рейтинг популярности Polza обновлён.')
    lines.append('\nℹ️ Другие реестры автоматически не обновляются. Списки моделей, платежи, подписки и отдельные функции бота не тестировались; платные запросы не отправлялись.')
    return '\n'.join(lines)
