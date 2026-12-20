"""Сортировка списка по цене в NC для одинакового объёма токенов."""
from app.ai.pricing import PolzaRate, PricingConfigurationError, model_credit_rate, polza_rates_per_thousand

SORT_LABELS = {'default': 'по умолчанию', 'name': 'название', 'input': 'цена входа', 'output': 'цена выхода'}


async def sort_entries(session, entries, settings, order):
    if order not in SORT_LABELS:
        order = 'default'
    if order == 'default':
        return entries
    if order == 'name':
        return sorted(entries, key=lambda entry: (entry[0].display_name.casefold(), entry[0].slug))
    enriched = []
    for entry in entries:
        model = entry[0]
        try:
            rate = await model_credit_rate(session, model)
            if isinstance(rate, PolzaRate):
                prices = polza_rates_per_thousand(rate)
            elif rate is not None:
                prices = (rate, rate)
            elif settings.usd_per_credit > 0 and model.price_in > 0 and model.price_out > 0:
                prices = (model.price_in / (1000 * settings.usd_per_credit), model.price_out / (1000 * settings.usd_per_credit))
            else:
                prices = None
        except (PricingConfigurationError, ValueError, ArithmeticError):
            prices = None
        value = prices[0 if order == 'input' else 1] if prices else None
        enriched.append((value is None, value or 0, model.display_name.casefold(), model.slug, entry))
    enriched.sort(key=lambda x: x[:4])
    return [row[-1] for row in enriched]


def verified_working(model):
    """Успешный ответ или проверка не равны гарантии будущего ответа."""
    if model.status in ('down', 'quota'):
        return False
    return model.status == 'ok' or (model.last_used_at is not None and not model.last_error)


def availability_rank(model, usable):
    if not usable or model.status in ('down', 'quota'):
        return 2
    return 0 if verified_working(model) else 1


def top_popular_ids(entries, ranks, limit=20):
    """Доступные модели с подтверждённой позицией в каталоге Polza."""
    candidates = [entry for entry in entries
                  if entry[2] and entry[0].status not in ('down', 'quota') and entry[0].slug in ranks]
    candidates.sort(key=lambda entry: ranks[entry[0].slug])
    return {entry[0].id for entry in candidates[:limit]}
