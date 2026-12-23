"""Тесты админ-функций: проверка всех подключений одной кнопкой."""

from __future__ import annotations

from types import SimpleNamespace


def test_api_list_kb_has_checkall_button():
    """В реестре API есть кнопка «🧪 Проверить все»."""
    from app.keyboards.admin import api_list_kb

    kb = api_list_kb([(1, "Groq", "ok")], 0, 1)
    texts = [btn.text for row in kb.inline_keyboard for btn in row]
    assert any("Проверить все" in t for t in texts)


async def test_api_checkall_handler(monkeypatch, session, user_factory, settings):
    """a:api_all: вызывает healthcheck_all, показывает сводку и список."""
    from app.admin import providers as providers_admin

    # Владелец — единственный, у кого есть MANAGE_KEYS
    owner = await user_factory(user_id=settings.owner_id)

    called = {}

    async def fake_healthcheck_all(s, st):
        called["yes"] = True
        return [
            ("Groq", "ok", ""),
            ("Gemini", "error", "401 Unauthorized"),
            ("OpenAI", "unconfigured", "ключ не задан"),
        ]

    monkeypatch.setattr(
        providers_admin.registry, "healthcheck_all", fake_healthcheck_all
    )

    class FakeMessage:
        def __init__(self):
            self.answers: list[str] = []
            self.edits: list[str] = []

        async def answer(self, text, **kwargs):
            self.answers.append(text)

        async def edit_text(self, text, **kwargs):
            self.edits.append(text)

    class FakeCallback:
        def __init__(self):
            self.data = "a:api_all"
            self.message = FakeMessage()
            self.answered: list = []

        async def answer(self, text=None, **kwargs):
            self.answered.append(text)

    cb = FakeCallback()
    state = SimpleNamespace()  # в этой ветке FSM не используется

    await providers_admin.cb_api(cb, session, owner, settings, state)

    assert called.get("yes") is True, "healthcheck_all не вызван"

    summary = "\n".join(cb.message.answers)
    assert "Проверка подключений" in summary
    assert "✅ Groq: работает" in summary
    assert "❌ Gemini: 401 Unauthorized" in summary
    assert "⚪ OpenAI: ключ не задан" in summary

    # Список реестра перерисован со свежими статусами
    assert cb.message.edits, "список подключений не перерисован"
    assert "Реестр API" in cb.message.edits[0]


async def test_api_pagination_routes_to_requested_page(monkeypatch):
    """Кнопки страниц передают номер страницы в обработчик списка."""
    from app.admin import providers as providers_admin

    calls = []

    async def allow(*args):
        return object()

    async def show_list(callback, session, user, settings, page):
        calls.append(page)

    monkeypatch.setattr(providers_admin, "ensure_admin", allow)
    monkeypatch.setattr(providers_admin, "_show_list", show_list)
    for data in ("a:api", "a:api:p:1", "a:api:p:0"):
        await providers_admin.cb_api(SimpleNamespace(data=data), None, None, None, None)
    assert calls == [0, 1, 0]


async def test_provider_card_and_polza_actions_are_routed(session, user_factory, settings):
    """Кнопка из реестра открывает карточку, действия попадают нужному провайдеру."""
    from unittest.mock import AsyncMock
    from sqlalchemy import select
    from app.admin import providers as providers_admin
    from app.database.models import Provider
    from app.states import AdminStates
    from app.keyboards.admin import api_list_kb

    owner = await user_factory(user_id=settings.owner_id)
    polza = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    other = (await session.execute(select(Provider).where(Provider.name == 'openai'))).scalar_one()
    class FakeMessage:
        def __init__(self):
            self.chat = SimpleNamespace(type='private')
            self.edits = []
            self.answers = []
        async def edit_text(self, text, **kwargs):
            self.edits.append((text, kwargs))
        async def answer(self, text, **kwargs):
            self.answers.append(text)
    class FakeCallback:
        def __init__(self, data):
            self.data = data
            self.message = FakeMessage()
            self.answer = AsyncMock()
    state = SimpleNamespace(clear=AsyncMock(), update_data=AsyncMock(), set_state=AsyncMock())
    kb = api_list_kb([(polza.id, polza.display_name, polza.status)], 0, 1)
    card = FakeCallback(kb.inline_keyboard[0][0].callback_data)
    await providers_admin.cb_api(card, session, owner, settings, state)
    assert card.message.edits and 'Polza.ai' in card.message.edits[0][0]
    markup = card.message.edits[0][1]['reply_markup']
    callbacks = [btn.callback_data for row in markup.inline_keyboard for btn in row]
    assert f'a:api:{polza.id}:polza_key' in callbacks

    key = FakeCallback(f'a:api:{polza.id}:polza_key')
    await providers_admin.cb_api(key, session, owner, settings, state)
    state.update_data.assert_awaited_once_with(polza_provider_id=polza.id)
    state.set_state.assert_awaited_once_with(AdminStates.polza_key)
    assert 'Отправьте ключ' in key.message.answers[0]

    old_other = other.enabled
    toggle = FakeCallback(f'a:api:{polza.id}:toggle')
    was_enabled = polza.enabled
    await providers_admin.cb_api(toggle, session, owner, settings, state)
    assert polza.enabled is not was_enabled
    assert other.enabled is old_other


async def test_provider_invalid_callback_is_answered(monkeypatch):
    from unittest.mock import AsyncMock
    from app.admin import providers as providers_admin
    monkeypatch.setattr(providers_admin, 'ensure_admin', AsyncMock(return_value=True))
    callback = SimpleNamespace(data='a:api:not-a-number', answer=AsyncMock())
    await providers_admin.cb_api(callback, None, None, None, None)
    callback.answer.assert_awaited_once_with('Неверное действие подключения', show_alert=True)


async def test_provider_model_list_paginates_and_escapes(session, user_factory, settings):
    from unittest.mock import AsyncMock
    from sqlalchemy import select
    from app.admin import providers as providers_admin
    from app.database.models import AIModel, Provider
    owner = await user_factory(user_id=settings.owner_id)
    provider = (await session.execute(select(Provider).where(Provider.name == 'polza'))).scalar_one()
    for i in range(8):
        session.add(AIModel(provider_id=provider.id, slug=f'test/model-{i}', display_name=f'<Модель {i}>',
                            category='text', capabilities='text', price_in=0, price_out=0, enabled=True))
    await session.commit()
    class FakeMessage:
        def __init__(self): self.edits = []
        async def edit_text(self, text, **kwargs): self.edits.append((text, kwargs))
    message = FakeMessage()
    callback = SimpleNamespace(data=f'a:api:{provider.id}:models', message=message, answer=AsyncMock())
    await providers_admin.cb_api(callback, session, owner, settings, SimpleNamespace())
    text, kwargs = message.edits[-1]
    assert '1/2' in text and '&lt;Модель' in text
    nav = [button.callback_data for row in kwargs['reply_markup'].inline_keyboard for button in row]
    assert f'a:api:{provider.id}:models_1' in nav
    callback.data = f'a:api:{provider.id}:models_1'
    await providers_admin.cb_api(callback, session, owner, settings, SimpleNamespace())
    assert '2/2' in message.edits[-1][0]


async def test_registry_lists_only_polza_but_preserves_legacy(session, user_factory, settings, monkeypatch):
    from unittest.mock import AsyncMock
    from sqlalchemy import select
    from app.admin import providers as admin
    from app.database.models import Provider, AIModel
    owner = await user_factory(user_id=settings.owner_id)
    shown = AsyncMock()
    monkeypatch.setattr(admin, 'admin_edit', shown)
    await admin._show_list(SimpleNamespace(), session, owner, settings, 0)
    keyboard = shown.await_args.args[2]
    labels = [button.text for row in keyboard.inline_keyboard for button in row]
    assert any('Polza' in label for label in labels)
    assert not any('OpenAI' in label or 'Ollama' in label for label in labels)
    assert (await session.execute(select(Provider).where(Provider.name == 'openai'))).scalar_one()
    await admin.cb_models_list(SimpleNamespace(data='a:models:0'), session, owner, settings)
    keyboard = shown.await_args.args[2]
    labels = [button.text for row in keyboard.inline_keyboard for button in row]
    assert not any('GPT-6 Luna' in label for label in labels)
    assert (await session.execute(select(AIModel).where(AIModel.slug == 'gpt-6-luna'))).scalar_one()
