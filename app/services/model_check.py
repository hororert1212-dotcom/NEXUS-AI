"""Короткая платная проверка доступного топа Polza без истории диалогов."""
from decimal import Decimal
from html import escape

from app.ai import router
from app.ai.model_sort import top_popular_ids
from app.ai.polza_catalog import load_popularity
from app.ai.pricing import PricingConfigurationError, is_polza, model_credit_rate
from app.ai.providers.base import ChatMessage
from app.services import chat_service
from app.services.limits import effective_plan

PROMPT = 'Привет'
MAX_TOKENS = 8
TIMEOUT = 15


async def candidates(session, user, settings):
    ranks, updated = await load_popularity(session)
    if not ranks:
        return [], updated
    entries = await router.list_for_user(session, effective_plan(user, settings).value, settings)
    checked = []
    for model, provider, usable, allowed in entries:
        if not is_polza(provider):
            continue
        if usable:
            try:
                await model_credit_rate(session, model)
            except PricingConfigurationError:
                usable = False
        checked.append((model, provider, usable, allowed))
    ids = top_popular_ids(checked, ranks)
    selected = [entry[0] for entry in checked if entry[0].id in ids]
    selected.sort(key=lambda model: ranks[model.slug])
    return [(model.slug, model.display_name) for model in selected], updated


async def run(session, user, settings, selected, progress=None):
    """Последовательно: одна сессия и баланс, без гонок между проверками."""
    lines = []
    spent = Decimal('0')
    for index, (slug, name) in enumerate(selected):
        try:
            outcome = await chat_service.handle_text(
                session, user, settings, PROMPT, kind='model_check', preferred_slug=slug,
                require_preferred=True, max_tokens=MAX_TOKENS, total_timeout=TIMEOUT,
                stateless_messages=[ChatMessage(role='user', content=PROMPT)],
            )
        except Exception:
            await session.rollback()
            lines.append(f'⚠️ {escape(name[:100])}: внутренняя ошибка, проверка остановлена')
            lines.append(f'⏭ Не проверено: {len(selected) - index - 1}. Резерв текущего запроса и расходы провайдера требуют проверки.')
            break
        spent += outcome.credits_spent
        if outcome.ok:
            label = '✅ ответила'
        else:
            labels = {'auth': '🔑 доступ отклонён (401/403)', 'timeout': '⏱ таймаут',
                      'rate_limit': '🚦 ограничение частоты', 'quota': '🪫 квота провайдера',
                      'unavailable': '🔌 недоступна', 'bad_request': '🚫 запрос отклонён',
                      'empty_response': '⚠️ пустой ответ', 'pricing_unconfigured': '⏭ цена не подтверждена',
                      'no_model': '⏭ модель недоступна', 'insufficient_credits': '🪙 недостаточно NC',
                      'budget_exceeded': '🛑 лимит бюджета', 'request_quota': '🛑 лимит запросов'}
            label = labels.get(outcome.error_kind, '⚠️ ошибка проверки')
        lines.append(f'{label} · {escape(name[:100])}')
        if not outcome.ok and outcome.error_kind in {'insufficient_credits', 'budget_exceeded', 'request_quota'}:
            lines.append(f'⏭ Остальные не проверены: {len(selected) - index - 1}.')
            break
        if progress and (index + 1) % 4 == 0 and index + 1 < len(selected):
            await progress(index + 1, len(selected))
    return ('⚡ <b>Проверка топ-20 доступных моделей Polza</b>\n' + '\n'.join(lines)
            + f'\n\nСписано: {spent:g} NC. Провайдер может учесть запросы с ошибкой или таймаутом. '
              'Успех означает только ответ на короткий запрос, не проверку качества.')
