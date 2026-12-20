"""Первоначальное заполнение базы данных (идемпотентно).

Содержит только подтверждённые идентификаторы моделей (проверены по
официальной документации провайдеров в декабре 2026). Список моделей
и провайдеров редактируется через админ-панель «🔑 Реестр API».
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

# (name, display, kind, base_url_env, api_key_env, priority, enabled)
PROVIDERS_SEED: list[tuple[str, str, str, str, str | None, int, bool]] = [
    ("openai", "OpenAI", "openai_compatible", "openai_base_url", "OPENAI_API_KEY", 10, True),
    ("gemini", "Google Gemini", "openai_compatible", "gemini_base_url", "GEMINI_API_KEY", 15, True),
    ("deepseek", "DeepSeek", "openai_compatible", "deepseek_base_url", "DEEPSEEK_API_KEY", 20, True),
    ("anthropic", "Anthropic Claude", "anthropic", "anthropic_base_url", "ANTHROPIC_API_KEY", 25, True),
    ("groq", "Groq", "openai_compatible", "groq_base_url", "GROQ_API_KEY", 30, True),
    ("openrouter", "OpenRouter", "openai_compatible", "openrouter_base_url", "OPENROUTER_API_KEY", 40, True),
    ("mistral", "Mistral AI", "openai_compatible", "mistral_base_url", "MISTRAL_API_KEY", 45, True),
    ("polza", "Polza.ai", "openai_compatible", "polza_base_url", "POLZA_API_KEY", 48, False),
    ("ollama", "Ollama (локальный)", "openai_compatible", "ollama_base_url", None, 50, False),
]

# (provider, slug, display, category, caps, is_free, allowed_plans,
#  context, max_out, price_in, price_out, priority, is_default, description)
MODELS_SEED: list[tuple] = [
    ("openai", "gpt-6-luna", "GPT-6 Luna", "text", "text", False,
     "trial,premium,pro", 0, 0, "0", "0", 8, True,
     "Быстрая модель OpenAI. Цену задайте в реестре."),
    ("openai", "gpt-6.3-astra", "GPT-6.3 Astra", "text", "text", False,
     "premium,pro", 0, 0, "0", "0", 5, False,
     "Флагманская модель OpenAI. Цену задайте в реестре."),
    ("deepseek", "deepseek-v4-flash", "DeepSeek V4 Flash", "text", "text", False,
     "trial,premium,pro", 0, 0, "0", "0", 20, False,
     "Быстрая и дешёвая модель DeepSeek. Цену задайте в реестре."),
    ("deepseek", "deepseek-v4-pro", "DeepSeek V4 Pro", "text", "text", False,
     "premium,pro", 0, 0, "0", "0", 25, False,
     "Продвинутая модель DeepSeek. Цену задайте в реестре."),
    ("gemini", "gemini-3.6-flash", "Gemini 3.6 Flash", "text", "text,vision", False,
     "trial,premium,pro", 1000000, 65536, "1.5", "7.5", 12, False,
     "Быстрая мультимодальная модель Google (текст и изображения)."),
    ("gemini", "gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite", "text", "text,vision", False,
     "trial,premium,pro", 1000000, 65536, "0.3", "2.5", 18, False,
     "Самая дешёвая модель Google с поддержкой изображений."),
    ("anthropic", "claude-sonnet-5-5", "Claude Sonnet 5.5", "text", "text,vision", False,
     "premium,pro", 1000000, 64000, "0", "0", 22, False,
     "Claude Sonnet 5.5. Цену задайте в реестре."),
    ("anthropic", "claude-haiku-5-5", "Claude Haiku 5.5", "text", "text", False,
     "trial,premium,pro", 0, 0, "0", "0", 28, False,
     "Быстрый Claude для массовых задач. Цену задайте в реестре."),
    ("groq", "openai/gpt-oss-120b", "GPT-OSS 120B (Groq)", "text", "text", True,
     "", 131072, 65536, "0.33", "0.71", 35, False,
     "Бесплатный тариф Groq (есть лимиты скорости)."),
    ("groq", "openai/gpt-oss-20b", "GPT-OSS 20B (Groq)", "text", "text", True,
     "", 131072, 65536, "0.17", "0.36", 38, False,
     "Бесплатный тариф Groq, компактная модель (лимиты скорости)."),
]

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
