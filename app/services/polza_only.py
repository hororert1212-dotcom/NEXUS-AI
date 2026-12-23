"""Одноразовое переключение на Polza без удаления моделей и пользовательских данных."""
from sqlalchemy import select

from app.ai import registry
from app.database.models import Provider
from app.services.settings_service import get_raw, set_value

POLICY_KEY = 'provider_policy_polza_only_v1'
CATALOG_KEY = 'provider_policy_polza_catalog_loaded_v1'


async def apply(session, settings):
    already_applied = bool(await get_raw(session, POLICY_KEY))
    providers = list((await session.execute(select(Provider))).scalars())
    if already_applied:
        # Случайно повторно включённые старые записи остаются сохранены, но не работают.
        changed = False
        for provider in providers:
            if provider.name != 'polza' and provider.enabled:
                provider.enabled = False
                changed = True
        if changed:
            await session.commit()
            registry.clear_adapters()
        return False
    polza = next((p for p in providers if p.name == 'polza'), None)
    if polza is None:
        return False
    await set_value(session, 'provider_policy_previous_enabled_v1', {p.name: p.enabled for p in providers}, settings.owner_id)
    for provider in providers:
        provider.enabled = provider.name == 'polza'
    await set_value(session, POLICY_KEY, True, settings.owner_id)
    await session.commit()
    registry.clear_adapters()
    return True


async def refresh_catalog(session, settings):
    """Один раз импортируем каталог; при сетевой ошибке повторим на следующем запуске."""
    from app.ai.polza_catalog import fetch_catalog, sync_catalog
    if await get_raw(session, CATALOG_KEY):
        return
    provider = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one_or_none()
    if not provider or not provider.enabled:
        return
    key = registry.resolve_key(provider, settings)
    if not key:
        return
    catalog = await fetch_catalog(key)
    await sync_catalog(session, provider, catalog, settings.owner_id)
    await set_value(session, CATALOG_KEY, True, settings.owner_id)
    await session.commit()
