"""Проверки используют только подставные модели и запросы, без вызовов Polza."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.admin import dashboard
from app.services import model_check


async def test_selection_is_available_polza_top_20_and_ordered(monkeypatch):
    models = [(SimpleNamespace(id=i, slug=f'm/{i}', status='ok', display_name=f'Модель {i}'),
               SimpleNamespace(name='polza', base_url='https://polza.ai/api/v1'), True, True) for i in range(25)]
    # У модели из верхней части отсутствует цена; другая выключена.
    models[1] = (*models[1][:2], False, True)
    models.append((SimpleNamespace(id=100, slug='other/1', status='ok', display_name='Чужая'),
                   SimpleNamespace(name='other', base_url='https://other.invalid'), True, True))
    monkeypatch.setattr(model_check, 'load_popularity', AsyncMock(return_value=({f'm/{i}': i for i in range(25)} | {'other/1': -1}, 'сегодня')))
    monkeypatch.setattr(model_check.router, 'list_for_user', AsyncMock(return_value=models))
    monkeypatch.setattr(model_check, 'model_credit_rate', AsyncMock(return_value=1))
    monkeypatch.setattr(model_check, 'effective_plan', lambda *args: SimpleNamespace(value='owner'))
    result, _ = await model_check.candidates(None, None, None)
    assert len(result) == 20
    assert [slug for slug, _ in result] == ['m/0'] + [f'm/{i}' for i in range(2, 21)]


async def test_run_is_light_stateless_reports_failures_and_stops_on_balance(monkeypatch):
    replies = [SimpleNamespace(ok=True, credits_spent=Decimal('1.2'), error_kind=None),
               SimpleNamespace(ok=False, credits_spent=Decimal('0'), error_kind='auth'),
               SimpleNamespace(ok=False, credits_spent=Decimal('0'), error_kind='insufficient_credits')]
    handle = AsyncMock(side_effect=replies)
    monkeypatch.setattr(model_check.chat_service, 'handle_text', handle)
    report = await model_check.run(None, None, None, [('a', '<a>'), ('b', 'b'), ('c', 'c'), ('d', 'd')])
    assert handle.await_count == 3
    for call in handle.await_args_list:
        assert call.kwargs['max_tokens'] == 8 and call.kwargs['total_timeout'] == 15
        assert call.kwargs['require_preferred'] is True
        assert [m.content for m in call.kwargs['stateless_messages']] == ['Привет']
    assert '&lt;a&gt;' in report and '401/403' in report
    assert 'Остальные не проверены: 1' in report and '1.2 NC' in report


async def test_preview_requires_owner_and_confirmation_is_single_use(session, user_factory, settings, monkeypatch):
    owner = await user_factory(user_id=settings.owner_id)
    admin = await user_factory(user_id=81232, role='admin')
    candidates = AsyncMock(return_value=([('a', 'A')], 'сегодня'))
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


async def test_no_ranking_and_failed_price_excluded(monkeypatch):
    from app.ai.pricing import PricingConfigurationError
    monkeypatch.setattr(model_check, 'load_popularity', AsyncMock(return_value=({}, None)))
    listing = AsyncMock()
    monkeypatch.setattr(model_check.router, 'list_for_user', listing)
    assert (await model_check.candidates(None, None, None))[0] == []
    listing.assert_not_awaited()
    model = SimpleNamespace(id=1, slug='m/1', status='ok', display_name='one')
    provider = SimpleNamespace(name='polza', base_url='https://polza.ai')
    monkeypatch.setattr(model_check, 'load_popularity', AsyncMock(return_value=({'m/1': 0}, 'date')))
    monkeypatch.setattr(model_check, 'effective_plan', lambda *args: SimpleNamespace(value='owner'))
    listing.return_value = [(model, provider, True, True)]
    monkeypatch.setattr(model_check, 'model_credit_rate', AsyncMock(side_effect=PricingConfigurationError('unknown')))
    assert (await model_check.candidates(None, None, None))[0] == []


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
