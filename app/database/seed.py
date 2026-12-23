"""Первоначальное заполнение базы данных (идемпотентно).

Модели Polza загружаются из каталога, а не из статического списка.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import select

from app.config import Settings, get_settings
from app.database.models import AIModel, Plan, PlanLimit, Provider, Setting

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

# Для новой базы создаётся только подключение Polza; модели импортируются из каталога.
PROVIDERS_SEED = [
    ("polza", "Polza.ai", "openai_compatible", "polza_base_url", "POLZA_API_KEY", 48, False),
]
MODELS_SEED: list[tuple] = []

# Лимиты по тарифам: >0 — квота, 0 — запрещено, -1 — без ограничений
PLAN_LIMITS_SEED: dict[str, dict[str, int]] = {
    "free":    dict(messages=20,  photo=2,  docs=1,  image_gen=1,  video=0, music=1,  sounds=2,  model3d=0),
    "trial":   dict(messages=50,  photo=5,  docs=3,  image_gen=3,  video=1, music=2,  sounds=5,  model3d=1),
    "premium": dict(messages=100, photo=15, docs=10, image_gen=7,  video=2, music=5,  sounds=15, model3d=2),
    "pro":     dict(messages=250, photo=30, docs=25, image_gen=15, video=5, music=10, sounds=30, model3d=5),
    "owner":   dict(messages=-1,  photo=-1, docs=-1, image_gen=-1, video=-1, music=-1, sounds=-1, model3d=-1),
}


async def seed_database(session: "AsyncSession", settings: Settings | None = None) -> None:
    """Заполняет базу эталонными данными (вызывается при каждом старте)."""
    settings = settings or get_settings()

    # --- Провайдеры ---
    existing_providers = {
        row.name for row in (await session.execute(select(Provider))).scalars()
    }
    for name, display, kind, base_attr, key_env, priority, enabled in PROVIDERS_SEED:
        if name in existing_providers:
            continue
        base_url = getattr(settings, base_attr, "") or ""
        session.add(
            Provider(
                name=name,
                display_name=display,
                kind=kind,
                base_url=base_url,
                api_key_env=key_env,
                enabled=enabled,
                priority=priority,
            )
        )
    await session.flush()

    providers_by_name = {
        p.name: p for p in (await session.execute(select(Provider))).scalars()
    }

    # --- Модели ---
    existing_slugs = {
        row.slug for row in (await session.execute(select(AIModel))).scalars()
    }
    for (
        provider_name, slug, display, category, caps, is_free, allowed_plans,
        context, max_out, price_in, price_out, priority, is_default, description,
    ) in MODELS_SEED:
        if slug in existing_slugs:
            continue
        provider = providers_by_name.get(provider_name)
        if provider is None:
            continue
        session.add(
            AIModel(
                provider_id=provider.id,
                slug=slug,
                display_name=display,
                description=description,
                category=category,
                capabilities=caps,
                is_free=is_free,
                allowed_plans=allowed_plans,
                context_length=context,
                max_output=max_out,
                price_in=Decimal(price_in),
                price_out=Decimal(price_out),
                priority=priority,
                is_default=is_default,
                enabled=True,
            )
        )

    # --- Лимиты тарифов ---
    existing_plans = {
        row.plan for row in (await session.execute(select(PlanLimit))).scalars()
    }
    for plan, limits in PLAN_LIMITS_SEED.items():
        if plan in existing_plans:
            continue
        session.add(PlanLimit(plan=plan, **limits))

    # --- Глобальные настройки (только если отсутствуют) ---
    settings_seed: dict[str, str] = {
        "payments_enabled": "true" if settings.payments_enabled else "false",
        "trial_promo_enabled": "true",
        "budget_daily_usd": str(settings.budget_daily_usd),
        "budget_monthly_usd": str(settings.budget_monthly_usd),
        "budget_trial_pool_usd": str(settings.budget_trial_pool_usd),
        "stars_usd_rate": str(settings.stars_usd_rate),
        "startup_seen": "false",
    }
    existing_keys = {
        row.key for row in (await session.execute(select(Setting))).scalars()
    }
    for key, value in settings_seed.items():
        if key not in existing_keys:
            session.add(Setting(key=key, value=value, updated_at=datetime.utcnow()))

    await session.commit()
