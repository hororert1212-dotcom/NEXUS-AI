"""Короткая платная проверка подключённых текстовых моделей Polza без истории."""
from decimal import Decimal
from html import escape

from app.ai import router
from app.ai import registry
from app.ai.pricing import PricingConfigurationError, is_polza, model_credit_rate
from app.ai.providers.base import ChatMessage
from app.services import chat_service
from app.services.limits import effective_plan

PROMPT = 'Привет'
MAX_TOKENS = 16
TIMEOUT = 15


async def candidates(session, user, settings):
    entries = await router.list_for_user(session, effective_plan(user, settings).value, settings, include_unavailable=True)
    selected = []
    skipped = 0
    for model, provider, usable, allowed in entries:
        if not is_polza(provider):
            continue
        # DOWN можно перепроверить, не включая модель для обычных пользователей.
        configured = bool(model.enabled and provider.enabled and registry.is_configured(provider, settings))
        if not allowed or not configured:
            skipped += 1
            continue
        try:
            await model_credit_rate(session, model)
        except PricingConfigurationError:
            skipped += 1
            continue
        selected.append((model.slug, model.display_name))
    return selected, skipped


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
                      'budget_exceeded': '🛑 лимит бюджета', 'request_quota': '🛑 лимит запросов',
                      'limit_exceeded': '🛑 лимит запросов'}
            label = labels.get(outcome.error_kind, '⚠️ ошибка проверки')
        lines.append(f'{label} · {escape(name[:100])} (<code>{escape(slug[:120])}</code>)')
        if not outcome.ok and outcome.error_kind in {'insufficient_credits', 'budget_exceeded', 'request_quota', 'limit_exceeded'}:
            lines.append(f'⏭ Остальные не проверены: {len(selected) - index - 1}.')
            break
        if progress and (index + 1) % 4 == 0 and index + 1 < len(selected):
            await progress(index + 1, len(selected))
    return ('⚡ <b>Проверка подключённых моделей Polza</b>\n' + '\n'.join(lines)
            + f'\n\nСписано: {spent:g} NC. Провайдер может учесть запросы с ошибкой или таймаутом. '
              'Успех означает только ответ на короткий запрос, не проверку качества.')


def report_pages(report, limit=3500):
    """Telegram ограничивает длину сообщения; строки с HTML не разрываем."""
    pages, current = [], ''
    for line in report.splitlines():
        if len(line) > limit:
            raise ValueError('Слишком длинная строка отчёта')
        addition = ('\n' if current else '') + line
        if len(current) + len(addition) > limit:
            pages.append(current)
            current = line
        else:
            current += addition
    if current:
        pages.append(current)
    return pages
