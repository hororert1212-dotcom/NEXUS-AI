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
