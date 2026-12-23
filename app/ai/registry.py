"""Единый реестр AI-провайдеров, моделей и адаптеров.

Отличает наличие API-ключа от успешной проверки подключения.
Статусы: ok / busy / quota / down / unconfigured.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import select

from app.ai.providers import (
    AnthropicProvider,
    BaseProvider,
    OpenAICompatibleProvider,
)
from app.config import Settings
from app.database.models import AIModel, ModelStatus, Provider, ProviderStatus

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

# Кеш адаптеров: provider_id -> адаптер
_adapters: dict[int, BaseProvider] = {}


class ModelAccessError(Exception):
    """Модель недоступна пользователю (тариф/права)."""

    def __init__(self, reason: str = "Модель недоступна на вашем тарифе"):
        self.reason = reason
        super().__init__(reason)


def resolve_key(provider: Provider, settings: Settings) -> Optional[str]:
    """Ключ провайдера: переменная окружения предпочтительнее БД."""
    if provider.api_key_env:
        # Имя OPENAI_API_KEY -> поле settings.openai_api_key
        value = getattr(settings, provider.api_key_env.lower(), None)
        if value:
            return str(value)
        value = os.environ.get(provider.api_key_env)
        if value:
            return value
    if provider.api_key:
        return provider.api_key
    return None


def is_configured(provider: Provider, settings: Settings) -> bool:
    """Есть ли у провайдера рабочий ключ (или он не требует ключа)."""
    if provider.kind == "openai_compatible" and "localhost" in provider.base_url:
        return True  # локальный сервер без ключа
    if "localhost" in provider.base_url or "127.0.0.1" in provider.base_url:
        return True
    return bool(resolve_key(provider, settings))


def get_adapter(provider: Provider, settings: Settings) -> BaseProvider:
    """Возвращает (и кеширует) адаптер провайдера."""
    cached = _adapters.get(provider.id)
    if cached is not None and cached.base_url == provider.base_url.rstrip("/"):
        # Обновляем ключ, если он появился после создания адаптера
        key = resolve_key(provider, settings)
        if key and cached.api_key != key:
            cached.api_key = key
            if hasattr(cached, "_client"):
                cached._client.headers["Authorization"] = f"Bearer {key}"
                if provider.kind == "anthropic":
                    cached._client.headers["x-api-key"] = key
        return cached

    key = resolve_key(provider, settings)
    if provider.kind == "anthropic":
        adapter: BaseProvider = AnthropicProvider(
            base_url=provider.base_url, api_key=key
        )
    else:
        adapter = OpenAICompatibleProvider(
            base_url=provider.base_url, api_key=key
        )
    _adapters[provider.id] = adapter
    return adapter


def clear_adapters() -> None:
    """Сброс кеша адаптеров (тесты, смена ключей)."""
    _adapters.clear()


async def get_model(
    session: "AsyncSession", slug: str
) -> tuple[Optional[AIModel], Optional[Provider]]:
    stmt = select(AIModel).where(AIModel.slug == slug)
    model = (await session.execute(stmt)).scalar_one_or_none()
    if model is None:
        return None, None
    provider = await session.get(Provider, model.provider_id)
    return model, provider


def effective_status(
    model: AIModel, provider: Provider, settings: Settings
) -> str:
    """Статус модели с учётом настроенности провайдера."""
    if not provider.enabled or not model.enabled:
        return ModelStatus.UNCONFIGURED.value
    if not is_configured(provider, settings):
        return ModelStatus.UNCONFIGURED.value
    if model.status in {
        ModelStatus.OK.value,
        ModelStatus.BUSY.value,
        ModelStatus.QUOTA.value,
        ModelStatus.DOWN.value,
    }:
        return model.status
    return ModelStatus.UNCONFIGURED.value


def model_usable(
    model: AIModel, provider: Provider, settings: Settings
) -> bool:
    return (
        model.enabled
        and provider.enabled
        and is_configured(provider, settings)
        and model.status != ModelStatus.DOWN.value
    )


async def model_selectable(session, model: AIModel, provider: Provider, settings: Settings) -> bool:
    """Безопасный список выбора; не удаляет настройки и не меняет статус модели."""
    if not model_usable(model, provider, settings) or model.status == ModelStatus.QUOTA.value:
        return False
    from app.services.polza_only import POLICY_KEY
    from app.services.settings_service import get_raw
    if await get_raw(session, POLICY_KEY) and provider.name != 'polza':
        return False
    from app.ai.pricing import is_polza, model_credit_rate, PricingConfigurationError
    if is_polza(provider):
        try:
            await model_credit_rate(session, model)
        except PricingConfigurationError:
            return False
    return True


async def usable_models(
    session: "AsyncSession",
    plan: str,
    settings: Settings,
    *,
    vision: bool = False,
) -> list[tuple[AIModel, Provider]]:
    """Доступные модели тарифа, отсортированные по приоритету.

    Бесплатный тариф получает только бесплатные модели.
    """
    from app.ai import capabilities

    rows = (
        await session.execute(
            select(AIModel, Provider)
            .join(Provider, AIModel.provider_id == Provider.id)
            .where(AIModel.enabled.is_(True), Provider.enabled.is_(True))
        )
    ).all()
    result: list[tuple[AIModel, Provider]] = []
    for model, provider in rows:
        if not capabilities.can_use(model, plan):
            continue
        if vision and not capabilities.has_vision(model):
            continue
        if not model_usable(model, provider, settings):
            continue
        result.append((model, provider))
    result.sort(key=lambda pair: (not pair[0].is_default, pair[0].priority, float(pair[0].price_in or 0)))
    return result


def ensure_access(model: AIModel, plan: str) -> None:
    """Проверка прав на модель (бросает ModelAccessError)."""
    from app.ai import capabilities

    if not capabilities.can_use(model, plan):
        if not capabilities.free_plan_access(model, plan):
            raise ModelAccessError(
                "🔒 Платная модель недоступна на тарифе FREE. "
                "Оформите подписку, чтобы открыть доступ."
            )
        raise ModelAccessError(
            "🔒 Модель недоступна на вашем тарифе. "
            "Посмотрите раздел «💎 Подписки»."
        )


async def healthcheck_all(
    session: "AsyncSession", settings: Settings
) -> list[tuple[str, str, str]]:
    """Проверяет все включённые провайдеры (реальный запрос списка моделей).

    Возвращает [(name, status, error)], обновляя строки провайдеров.
    """
    providers = list(
        (await session.execute(select(Provider).where(Provider.enabled.is_(True)))).scalars()
    )
    results: list[tuple[str, str, str]] = []
    for provider in providers:
        if not is_configured(provider, settings):
            provider.status = ProviderStatus.UNCONFIGURED.value
            provider.last_check_at = datetime.utcnow()
            provider.last_error = "ключ не задан"
            results.append((provider.name, "unconfigured", "ключ не задан"))
            continue
        adapter = get_adapter(provider, settings)
        health = await adapter.healthcheck()
        provider.last_check_at = datetime.utcnow()
        if health.ok:
            provider.status = ProviderStatus.OK.value
            provider.last_error = None
            results.append((provider.name, "ok", ""))
        else:
            provider.status = ProviderStatus.ERROR.value
            provider.last_error = health.error[:255]
            results.append((provider.name, "error", health.error))
    await session.flush()
    return results


async def healthcheck_one(
    session: "AsyncSession", provider: Provider, settings: Settings
) -> HealthResult:
    """Проверка одного провайдера (обновляет строку в БД)."""
    from app.ai.providers.base import HealthResult as _HR

    if not is_configured(provider, settings):
        provider.status = ProviderStatus.UNCONFIGURED.value
        provider.last_check_at = datetime.utcnow()
        provider.last_error = "ключ не задан"
        await session.flush()
        return _HR(ok=False, error="ключ не задан")
    adapter = get_adapter(provider, settings)
    health = await adapter.healthcheck()
    provider.last_check_at = datetime.utcnow()
    if health.ok:
        provider.status = ProviderStatus.OK.value
        provider.last_error = None
    else:
        provider.status = ProviderStatus.ERROR.value
        provider.last_error = health.error[:255]
    await session.flush()
    return health


async def update_model_status(
    session: "AsyncSession",
    model: AIModel,
    status: str,
    error: Optional[str] = None,
) -> None:
    model.status = status
    model.last_checked_at = datetime.utcnow()
    if error:
        model.last_error = error[:255]
    await session.flush()
