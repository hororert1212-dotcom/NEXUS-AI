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
