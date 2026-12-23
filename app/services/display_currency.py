"""Расчётные эквиваленты NC. Не используется в платёжном биллинге."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from xml.etree import ElementTree

import httpx

NC_PER_STAR = Decimal('3000')
RUB_PER_STAR = Decimal('1.4932')
LABELS = {'RUB': '₽', 'USD': '$', 'KZT': '₸', 'STAR': '⭐', 'NC': 'NC'}
_rates = None
_cached_at = None
_failed_at = None
_lock = asyncio.Lock()


class RatesUnavailable(ValueError):
    pass


def parse_cbr(content: bytes, today: date | None = None) -> dict[str, Decimal]:
    try:
        if len(content) > 500_000 or b'<!DOCTYPE' in content.upper() or b'<!ENTITY' in content.upper():
            raise ValueError
        root = ElementTree.fromstring(content)
        published = datetime.strptime(root.attrib['Date'], '%d.%m.%Y').date()
        today = today or date.today()
        if published > today or today - published > timedelta(days=7):
            raise ValueError
        values = {}
        for row in root.findall('Valute'):
            code = row.findtext('CharCode')
            if code in {'USD', 'KZT'}:
                if code in values:
                    raise ValueError
                nominal = Decimal(row.findtext('Nominal'))
                value = Decimal(row.findtext('Value').replace(',', '.'))
                if not nominal.is_finite() or not value.is_finite() or not 0 < nominal < 1000000 or not 0 < value < 1000000:
                    raise ValueError
                values[code] = value / nominal
        if set(values) != {'USD', 'KZT'}:
            raise ValueError
        return values
    except Exception as exc:
        raise RatesUnavailable('Курсы ЦБ недоступны или устарели') from exc


async def get_rates() -> dict[str, Decimal]:
    global _rates, _cached_at, _failed_at
    async with _lock:
        if (_rates is not None and _cached_at and _cached_at.date() == datetime.utcnow().date()
                and datetime.utcnow() - _cached_at < timedelta(hours=6)):
            return _rates
        if _failed_at and datetime.utcnow() - _failed_at < timedelta(seconds=30):
            raise RatesUnavailable('Курс ЦБ временно недоступен. Попробуйте позже.')
        try:
            async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
                response = await client.get('https://www.cbr.ru/scripts/XML_daily.asp')
                response.raise_for_status()
                rates = parse_cbr(response.content)
            _rates, _cached_at, _failed_at = rates, datetime.utcnow(), None
            return rates
        except (httpx.HTTPError, RatesUnavailable) as exc:
            _failed_at = datetime.utcnow()
            raise RatesUnavailable('Не удалось получить актуальный курс ЦБ. Попробуйте позже.') from exc


async def to_nc(amount: Decimal, currency: str) -> int:
    if not amount.is_finite() or amount < 0 or amount > Decimal('10000000'):
        raise ValueError('Недопустимая сумма')
    if currency == 'NC':
        if amount != amount.to_integral_value():
            raise ValueError('Количество NC должно быть целым')
        result = amount
    elif currency == 'STAR':
        result = amount * NC_PER_STAR
    elif currency == 'RUB':
        result = amount * NC_PER_STAR / RUB_PER_STAR
    elif currency in {'USD', 'KZT'}:
        rates = await get_rates()
        result = amount * rates[currency] * NC_PER_STAR / RUB_PER_STAR
    else:
        raise ValueError('Неизвестная валюта')
    result = int(result.quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    if result > 10_000_000:
        raise ValueError('Превышен лимит 10 000 000 NC')
    return result


async def format_balance(session, user_id: int, nc) -> str:
    from app.services.settings_service import get_raw
    currency = await get_raw(session, f'display_currency:{user_id}') or 'RUB'
    if currency not in LABELS:
        currency = 'NC'
    if currency == 'NC':
        return f'{nc:g} NC'
    stars = Decimal(nc) / NC_PER_STAR
    try:
        if currency == 'STAR':
            result = stars
        else:
            result = stars * RUB_PER_STAR
            if currency in {'USD', 'KZT'}:
                result /= (await get_rates())[currency]
    except RatesUnavailable:
        from app.services.interface_language import language
        lang = await language(session, user_id)
        message = {'ru': 'курс временно недоступен', 'en': 'exchange rate temporarily unavailable',
                   'kk': 'валюта бағамы уақытша қолжетімсіз'}[lang]
        return f'{nc:g} NC ({message})'
    precision = Decimal('1') if currency == 'KZT' else Decimal('0.01')
    result = result.quantize(precision, rounding=ROUND_HALF_UP)
    return f'≈ {result:f} {LABELS[currency]} ({nc:g} NC)'


async def format_charge(session, user_id: int, nc) -> str:
    """Отображает уже списанные NC, не меняя их и не выдавая эквивалент за платёж."""
    try:
        value = await format_balance(session, user_id, nc)
    except Exception:
        # Ошибка интерфейса или курса никогда не должна скрывать ответ ИИ.
        return f'−{nc:g} NC'
    if value.startswith('≈ '):
        value = '≈ −' + value[2:]
        return value.replace(' (', ' (−', 1)
    return '−' + value
