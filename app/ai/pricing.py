"""Расчёт стоимости запросов: USD и NEXUS Credits (Decimal, без float)."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from app.config import Settings, get_settings

MILLION = Decimal("1000000")


def estimate_tokens(text: str) -> int:
    """Грубая оценка токенов (~4 символа на токен для английского,
    ~2.5 для русского — берём консервативно 3)."""
    if not text:
        return 0
    return max(1, len(text) // 3)


def estimate_cost_usd(
    tokens_in: int,
    tokens_out: int,
    price_in: Decimal,
    price_out: Decimal,
    reasoning_tokens: int = 0,
    price_reasoning: Optional[Decimal] = None,
) -> Decimal:
    """Стоимость запроса в USD по тарифам конкретной модели."""
    cost = (
        Decimal(tokens_in) * Decimal(price_in) / MILLION
        + Decimal(tokens_out) * Decimal(price_out) / MILLION
    )
    if reasoning_tokens > 0:
        rate = price_reasoning if price_reasoning is not None else price_out
        cost += Decimal(reasoning_tokens) * Decimal(rate) / MILLION
    return cost.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def usd_to_credits(usd: Decimal, settings: Optional[Settings] = None) -> Decimal:
    """Перевод USD в NC (1000 NC = 0.01 USD)."""
    settings = settings or get_settings()
    if usd <= 0:
        return Decimal("0")
    return (usd / settings.usd_per_credit).quantize(
        Decimal("0.001"), rounding=ROUND_HALF_UP
    )


def credits_to_usd(credits: Decimal, settings: Optional[Settings] = None) -> Decimal:
    settings = settings or get_settings()
    if credits <= 0:
        return Decimal("0")
    return (credits * settings.usd_per_credit).quantize(Decimal("0.000001"))


def cost_for_model(
    model,
    tokens_in: int,
    tokens_out: int,
    reasoning_tokens: int = 0,
    settings: Optional[Settings] = None,
) -> tuple[Decimal, Decimal]:
    """(cost_usd, cost_credits) для модели; бесплатные модели — 0."""
    usd = estimate_cost_usd(
        tokens_in,
        tokens_out,
        Decimal(model.price_in or 0),
        Decimal(model.price_out or 0),
        reasoning_tokens,
        Decimal(model.price_reasoning) if model.price_reasoning is not None else None,
    )
    if getattr(model, "is_free", False):
        return Decimal("0"), Decimal("0")
    return usd, usd_to_credits(usd, settings)


async def model_credit_rate(session, model) -> Optional[Decimal]:
    """Явный тариф NC/1000 токенов, иначе 10 для бесплатных/без цены.

    Для платных моделей с ценой провайдера прежний USD→NC курс сохраняется.
    Админский тариф отделён от себестоимости провайдера.
    """
    from app.services.settings_service import get_raw
    value = await get_raw(session, f"model_nc_rate:{model.id}")
    if value is not None:
        rate = Decimal(value)
        if not rate.is_finite() or rate <= 0:
            raise ValueError("Некорректный тариф модели")
        return rate
    if Decimal(model.price_in or 0) <= 0 and Decimal(model.price_out or 0) <= 0:
        return Decimal("10")
    return None


def charge_for_model(model, tokens_in: int, tokens_out: int, reasoning_tokens: int,
                     rate: Optional[Decimal], settings: Optional[Settings] = None) -> tuple[Decimal, Decimal]:
    """Цена для пользователя отдельно от фактической стоимости провайдера.

    Reasoning не суммируется с выходом второй раз для тарифа NC/1000:
    у OpenAI-совместимых API reasoning входит в completion_tokens.
    """
    usd, _ = cost_for_model(model, tokens_in, tokens_out, reasoning_tokens, settings)
    if rate is not None:
        charge = (Decimal(max(0, tokens_in) + max(0, tokens_out)) * rate / Decimal(1000)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    else:
        # Флаг FREE определяет доступ к модели, а не бесплатность для клиента.
        quoted_usd = estimate_cost_usd(tokens_in, tokens_out, Decimal(model.price_in or 0),
                                       Decimal(model.price_out or 0), reasoning_tokens,
                                       Decimal(model.price_reasoning) if model.price_reasoning is not None else None)
        charge = usd_to_credits(quoted_usd, settings)
    # Ни один успешный запрос с непустым содержимым не бесплатен.
    if tokens_in + tokens_out > 0:
        charge = max(charge, Decimal("0.001"))
    return usd, charge
