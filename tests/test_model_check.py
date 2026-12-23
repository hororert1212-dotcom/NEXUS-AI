"""Проверки используют только подставные модели и запросы, без вызовов Polza."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.admin import dashboard
from app.services import model_check


async def test_selection_includes_all_connected_even_without_ranking(monkeypatch):
    models = [(SimpleNamespace(id=i, slug=f'm/{i}', status='down' if i == 1 else 'ok', display_name=f'Модель {i}', enabled=True),
               SimpleNamespace(name='polza', base_url='https://polza.ai/api/v1', enabled=True), i != 1, True) for i in range(25)]
    models.append((SimpleNamespace(id=100, slug='other/1', status='ok', display_name='Чужая', enabled=True),
                   SimpleNamespace(name='other', base_url='https://other.invalid', enabled=True), True, True))
    monkeypatch.setattr(model_check.registry, 'is_configured', lambda *args: True)
    monkeypatch.setattr(model_check.router, 'list_for_user', AsyncMock(return_value=models))
    monkeypatch.setattr(model_check, 'model_credit_rate', AsyncMock(return_value=1))
    monkeypatch.setattr(model_check, 'effective_plan', lambda *args: SimpleNamespace(value='owner'))
    result, skipped = await model_check.candidates(None, None, None)
    assert len(result) == 25 and skipped == 0
    assert result[1][0] == 'm/1'


async def test_run_is_light_stateless_reports_failures_and_stops_on_balance(monkeypatch):
    replies = [SimpleNamespace(ok=True, credits_spent=Decimal('1.2'), error_kind=None),
               SimpleNamespace(ok=False, credits_spent=Decimal('0'), error_kind='rate_limit'),
               SimpleNamespace(ok=False, credits_spent=Decimal('0'), error_kind='insufficient_credits')]
    handle = AsyncMock(side_effect=replies)
    monkeypatch.setattr(model_check.chat_service, 'handle_text', handle)
    report = await model_check.run(None, None, None, [('a', '<a>'), ('b', 'b'), ('c', 'c'), ('d', 'd')])
    assert handle.await_count == 3
    for call in handle.await_args_list:
        assert call.kwargs['max_tokens'] == 16 and call.kwargs['total_timeout'] == 15
        assert call.kwargs['require_preferred'] is True
        assert [m.content for m in call.kwargs['stateless_messages']] == ['Привет']
    assert '&lt;a&gt;' in report and 'ограничение частоты' in report
    assert 'Остальные не проверены: 1' in report and '1.2 NC' in report


async def test_preview_requires_owner_and_confirmation_is_single_use(session, user_factory, settings, monkeypatch):
    owner = await user_factory(user_id=settings.owner_id)
    admin = await user_factory(user_id=81232, role='admin')
    candidates = AsyncMock(return_value=([('a', 'A')], 0))
    run = AsyncMock(return_value='отчёт')
    monkeypatch.setattr(model_check, 'candidates', candidates)
    monkeypatch.setattr(model_check, 'run', run)
    msg = SimpleNamespace(chat=SimpleNamespace(type='private'), answer=AsyncMock(), edit_text=AsyncMock())
    cb = SimpleNamespace(data='a:model_check', message=msg, answer=AsyncMock())
    await dashboard.cb_model_check_preview(cb, session, admin, settings)
    candidates.assert_not_awaited()
    await dashboard.cb_model_check_preview(cb, session, owner, settings)
    assert 'Это платно' in msg.answer.await_args.args[0]
    token = dashboard._model_check_confirmations[owner.telegram_id][0]
    cb.data = f'a:model_check_run:{token}'
    await dashboard.cb_model_check_run(cb, session, owner, settings)
    run.assert_awaited_once()
    await dashboard.cb_model_check_run(cb, session, owner, settings)
    run.assert_awaited_once()
    assert cb.answer.await_args.kwargs['show_alert']


async def test_diagnostic_failure_does_not_disable_model(session, user_factory, settings):
    from sqlalchemy import select
    from app.database.models import AIModel
    from app.services.usage import record_error
    model = (await session.execute(select(AIModel).limit(1))).scalar_one()
    model.status = 'ok'
    user = await user_factory(user_id=81234)
    await record_error(session, user=user, model=model, kind='model_check', error_kind='auth')
    assert model.status == 'ok'


async def test_unpriced_models_are_counted_as_skipped(monkeypatch):
    from app.ai.pricing import PricingConfigurationError
    model = SimpleNamespace(id=1, slug='m/1', status='ok', display_name='one', enabled=True)
    provider = SimpleNamespace(name='polza', base_url='https://polza.ai', enabled=True)
    monkeypatch.setattr(model_check, 'effective_plan', lambda *args: SimpleNamespace(value='owner'))
    monkeypatch.setattr(model_check.registry, 'is_configured', lambda *args: True)
    monkeypatch.setattr(model_check.router, 'list_for_user', AsyncMock(return_value=[(model, provider, True, True)]))
    monkeypatch.setattr(model_check, 'model_credit_rate', AsyncMock(side_effect=PricingConfigurationError('unknown')))
    assert await model_check.candidates(None, None, None) == ([], 1)


async def test_unexpected_failure_stops_and_never_exposes_error(monkeypatch):
    handler = AsyncMock(side_effect=RuntimeError('sensitive key'))
    monkeypatch.setattr(model_check.chat_service, 'handle_text', handler)
    session = SimpleNamespace(rollback=AsyncMock())
    report = await model_check.run(session, None, None, [('a', 'A'), ('b', 'B')])
    assert handler.await_count == 1
    assert 'sensitive key' not in report
    assert 'Не проверено: 1' in report
    session.rollback.assert_awaited_once()


async def test_expired_confirmation_does_not_run(session, user_factory, settings, monkeypatch):
    owner = await user_factory(user_id=settings.owner_id)
    monkeypatch.setitem(dashboard._model_check_confirmations, owner.telegram_id, ('expired', 0, [('a', 'A')]))
    runner = AsyncMock()
    monkeypatch.setattr(model_check, 'run', runner)
    msg = SimpleNamespace(chat=SimpleNamespace(type='private'), edit_text=AsyncMock())
    cb = SimpleNamespace(data='a:model_check_run:expired', message=msg, answer=AsyncMock())
    await dashboard.cb_model_check_run(cb, session, owner, settings)
    runner.assert_not_awaited()
    assert cb.answer.await_args.kwargs['show_alert']


async def test_report_pagination_keeps_html_and_all_lines():
    from html.parser import HTMLParser
    report = '<b>Проверка</b>\n' + '\n'.join(f'✅ model-{i} &amp; test' for i in range(800))
    pages = model_check.report_pages(report)
    assert len(pages) > 1 and all(len(page) <= 3500 for page in pages)
    assert '\n'.join(pages) == report
    for page in pages:
        HTMLParser().feed(page)


async def test_auth_failure_does_not_skip_other_models(monkeypatch):
    handler = AsyncMock(return_value=SimpleNamespace(ok=False, credits_spent=Decimal('0'), error_kind='auth'))
    monkeypatch.setattr(model_check.chat_service, 'handle_text', handler)
    report = await model_check.run(None, None, None, [('a', 'A'), ('b', 'B')])
    assert handler.await_count == 2
    assert report.count('401/403') == 2


async def test_diagnostic_can_reach_down_model_without_auto_fallback(monkeypatch):
    from app.services import chat_service
    from app.ai.pricing import PricingConfigurationError
    model = SimpleNamespace(slug='m/1', enabled=True, status='down')
    provider = SimpleNamespace(name='polza', base_url='https://polza.ai', enabled=True)
    monkeypatch.setattr(chat_service.registry, 'get_model', AsyncMock(return_value=(model, provider)))
    monkeypatch.setattr(chat_service.registry, 'is_configured', lambda *args: True)
    monkeypatch.setattr(chat_service.registry, 'ensure_access', lambda *args: None)
    monkeypatch.setattr(chat_service.limits_service, 'effective_plan', lambda *args: SimpleNamespace(value='owner'))
    pricing = AsyncMock(side_effect=PricingConfigurationError())
    monkeypatch.setattr(chat_service.pricing, 'model_credit_rate', pricing)
    monkeypatch.setattr(chat_service.router, 'pick_model', AsyncMock())
    result = await chat_service.handle_text(None, SimpleNamespace(telegram_id=1), None, 'Привет', kind='model_check', preferred_slug='m/1', require_preferred=True)
    assert result.error_kind == 'pricing_unconfigured'
    pricing.assert_awaited_once()
    chat_service.router.pick_model.assert_not_awaited()


async def test_large_report_is_delivered_in_pages(session, user_factory, settings, monkeypatch):
    owner = await user_factory(user_id=settings.owner_id)
    monkeypatch.setattr(model_check, 'candidates', AsyncMock(return_value=([('m/1', 'Одна')], 3)))
    report = '<b>Итог</b>\n' + '\n'.join(f'✅ модель {i}' for i in range(900))
    monkeypatch.setattr(model_check, 'run', AsyncMock(return_value=report))
    msg = SimpleNamespace(chat=SimpleNamespace(type='private'), answer=AsyncMock(), edit_text=AsyncMock())
    cb = SimpleNamespace(data='a:model_check', message=msg, answer=AsyncMock())
    await dashboard.cb_model_check_preview(cb, session, owner, settings)
    warning = msg.answer.await_args.args[0]
    assert '16 выходных токенов' in warning and 'Пропущено до запуска: 3' in warning
    token = dashboard._model_check_confirmations[owner.telegram_id][0]
    msg.answer.reset_mock()
    cb.data = f'a:model_check_run:{token}'
    await dashboard.cb_model_check_run(cb, session, owner, settings)
    pages = model_check.report_pages(report)
    assert msg.edit_text.await_args_list[-1].args[0] == pages[0]
    assert [c.args[0] for c in msg.answer.await_args_list] == pages[1:]
