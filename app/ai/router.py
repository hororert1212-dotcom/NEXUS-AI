"""AUTO AI — автоматический выбор модели.

Подбирает модель по задаче, тарифу, доступным возможностям,
остатку кредитов, стоимости и состоянию провайдера.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from app.ai import capabilities, registry
from app.config import Settings
from app.database.models import AIModel, ModelStatus, Provider

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession


async def pick_model(
    session: "AsyncSession",
    plan: str,
    settings: Settings,
    *,
    vision: bool = False,
    task: str = "chat",
    preferred_slug: Optional[str] = None,
) -> tuple[Optional[AIModel], Optional[Provider], str]:
    """Выбирает модель.

    Возвращает (model, provider, reason). reason объясняет выбор
    или причину отказа (для сообщения пользователю).
    """
    # 1. Явный выбор пользователя
    if preferred_slug:
        model, provider = await registry.get_model(session, preferred_slug)
        if model is not None and provider is not None:
            try:
                if model.enabled and provider.enabled:
                    registry.ensure_access(model, plan)
                    if registry.model_usable(model, provider, settings):
                        if vision and not capabilities.has_vision(model):
                            pass  # не подходит для изображений — ищем дальше
                        else:
                            return model, provider, "user_choice"
            except registry.ModelAccessError as exc:
                # Выбранная модель недоступна — пробуем AUTO
                fallback_reason = exc.reason
                model, provider = await _auto_pick(
                    session, plan, settings, vision=vision, task=task
                )
                if model is not None:
                    return model, provider, fallback_reason
                return None, None, fallback_reason

    model, provider = await _auto_pick(
        session, plan, settings, vision=vision, task=task
    )
    if model is None:
        return None, None, _no_model_reason(plan, settings, vision)
    return model, provider, "auto"


async def _auto_pick(
    session: "AsyncSession",
    plan: str,
    settings: Settings,
    *,
    vision: bool,
    task: str,
) -> tuple[Optional[AIModel], Optional[Provider]]:
    candidates = await registry.usable_models(
        session, plan, settings, vision=vision
    )
    if not candidates:
        return None, None

    def sort_key(pair: tuple[AIModel, Provider]):
        model, _ = pair
        caps = capabilities.capabilities_of(model)
        task_bonus = 0
        # Небольшой приоритет моделям с подходящей возможностью
        if task == "code" and "code" in caps:
            task_bonus -= 5
        if task == "math" and "math" in caps:
            task_bonus -= 5
        return (
            0 if model.is_default else 1,
            model.priority + task_bonus,
            float(model.price_in or 0),
            model.slug,
        )

    model, provider = sorted(candidates, key=sort_key)[0]
    return model, provider


def _no_model_reason(plan: str, settings: Settings, vision: bool) -> str:
    if not settings.is_configured:
        return (
            "⚙️ Ни одна нейросеть не настроена.\n"
            "Владелец должен добавить API-ключ в .env или раздел "
            "«🔑 Реестр API» админ-панели."
        )
    if vision:
        return (
            "📷 Нет доступных мультимодальных (vision) моделей "
            "для вашего тарифа."
        )
    return (
        "🪫 Нет моделей, доступных вашему тарифу и настроенных провайдерам.\n"
        "Попробуйте позже или обратитесь в поддержку."
    )


async def list_for_user(
    session: "AsyncSession", plan: str, settings: Settings, *, include_unavailable: bool = False
) -> list[tuple[AIModel, Provider, bool, bool]]:
    """Все модели для показа в меню: (model, provider, usable, allowed)."""
    from sqlalchemy import select

    from app.database.models import AIModel, Provider

    rows = (
        await session.execute(
            select(AIModel, Provider)
            .join(Provider, AIModel.provider_id == Provider.id)
            .order_by(AIModel.priority, AIModel.display_name)
        )
    ).all()
    from app.services.settings_service import get_raw
    from app.services.polza_only import POLICY_KEY
    polza_only = bool(await get_raw(session, POLICY_KEY))
    result: list[tuple[AIModel, Provider, bool, bool]] = []
    for model, provider in rows:
        if polza_only and provider.name != 'polza':
            continue
        allowed = capabilities.can_use(model, plan)
        if polza_only and not include_unavailable:
            # Старые и неподтверждённые модели не показываем пользователям,
            # но оставляем в базе и в отдельной проверке владельца.
            if not registry.model_usable(model, provider, settings) or model.status == 'quota':
                continue
            from app.ai.pricing import model_credit_rate, PricingConfigurationError
            try:
                await model_credit_rate(session, model)
            except PricingConfigurationError:
                continue
        usable = allowed and registry.model_usable(model, provider, settings)
        result.append((model, provider, usable, allowed))
    return result
