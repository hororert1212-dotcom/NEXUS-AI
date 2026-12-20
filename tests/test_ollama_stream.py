"""Потоковые ответы Ollama без сетевого соединения."""
import json
import httpx
import pytest

from app.ai.providers.base import ChatMessage, ProviderError
from app.ai.providers.openai_compatible import OpenAICompatibleProvider


async def test_stream_collects_text_and_usage():
    seen = []
    events = [
        {"choices": [{"delta": {"content": "При"}}]},
        {"choices": [{"delta": {"content": "вет"}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}},
    ]
    body = "".join("data: " + json.dumps(event, ensure_ascii=False) + "\n\n" for event in events) + "data: [DONE]\n\n"
    def respond(request):
        assert json.loads(request.content)["stream_options"] == {"include_usage": True}
        return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})
    provider = OpenAICompatibleProvider("http://localhost/v1", None)
    await provider._client.aclose()
    provider._client = httpx.AsyncClient(base_url="http://localhost/v1", transport=httpx.MockTransport(respond))
    try:
        result = await provider.chat_stream("qwen2.5:1.5b", [ChatMessage("user", "тест")], on_delta=seen.append)
        assert result.text == "Привет" and seen == ["При", "вет"]
        assert (result.usage.tokens_in, result.usage.tokens_out) == (7, 3)
    finally:
        await provider.aclose()


async def test_incomplete_stream_is_failure():
    response = 'data: {"choices":[{"delta":{"content":"часть"}}]}\n\n'
    provider = OpenAICompatibleProvider("http://localhost/v1", None)
    await provider._client.aclose()
    provider._client = httpx.AsyncClient(base_url="http://localhost/v1", transport=httpx.MockTransport(lambda request: httpx.Response(200, text=response)))
    try:
        with pytest.raises(ProviderError):
            await provider.chat_stream("qwen", [ChatMessage("user", "тест")], on_delta=lambda _: None)
    finally:
        await provider.aclose()


async def test_stream_integrates_with_billing_and_history(session, user_factory, settings, monkeypatch):
    from sqlalchemy import select
    from app.ai import router, registry
    from app.ai.providers.base import ChatResult, Usage
    from app.database.models import AIModel, Provider
    from app.database.repositories.dialogs import get_active_dialog, get_history
    from app.services.chat_service import handle_text

    user = await user_factory(user_id=7400, credits="1000")
    provider = (await session.execute(select(Provider).where(Provider.name == "ollama"))).scalar_one()
    provider.enabled = True
    model = AIModel(provider_id=provider.id, slug="qwen-test", display_name="Qwen", enabled=True)
    session.add(model)
    await session.flush()

    async def pick(*args, **kwargs):
        return model, provider, "user_choice"

    class FakeStream:
        async def chat(self, *args, **kwargs):
            raise AssertionError("Ожидался потоковый запрос")

        async def chat_stream(self, slug, messages, *, on_delta, **kwargs):
            on_delta("При")
            on_delta("вет")
            return ChatResult(text="Привет", usage=Usage(tokens_in=10, tokens_out=5), latency_ms=100)

    monkeypatch.setattr(router, "pick_model", pick)
    monkeypatch.setattr(registry, "get_adapter", lambda *args: FakeStream())
    deltas = []
    outcome = await handle_text(session, user, settings, "тест", on_delta=deltas.append)
    assert outcome.ok and outcome.credits_spent > 0 and deltas == ["При", "вет"]
    dialog = await get_active_dialog(session, user.telegram_id)
    history = await get_history(session, dialog.id)
    assert [item.content for item in history] == ["тест", "Привет"]


async def test_live_cost_estimate_changes_but_final_uses_actual_usage(session, user_factory, settings, monkeypatch):
    from decimal import Decimal
    from sqlalchemy import select
    from app.ai import router, registry
    from app.ai.providers.base import ChatResult, Usage
    from app.database.models import AIModel, Provider
    from app.services.chat_service import handle_text

    user = await user_factory(user_id=8230, credits="1000")
    provider = (await session.execute(select(Provider).where(Provider.name == "ollama"))).scalar_one()
    provider.enabled = True
    model = AIModel(provider_id=provider.id, slug="qwen-estimate", display_name="Qwen", enabled=True)
    session.add(model)
    await session.flush()
    async def pick(*args, **kwargs):
        return model, provider, "user_choice"
    class FakeStream:
        async def chat(self, *args, **kwargs):
            raise AssertionError("Ожидался поток")
        async def chat_stream(self, model, messages, *, on_delta, **kwargs):
            on_delta("а" * 30)
            on_delta("б" * 30)
            return ChatResult(text="а" * 30 + "б" * 30, usage=Usage(tokens_in=100, tokens_out=50), latency_ms=5)
    monkeypatch.setattr(router, "pick_model", pick)
    monkeypatch.setattr(registry, "get_adapter", lambda *args: FakeStream())
    estimates, reserves = [], []
    outcome = await handle_text(session, user, settings, "тест", on_delta=lambda _: None,
                                on_reserved=lambda model, reserve: reserves.append(reserve),
                                on_estimate=lambda tin, tout, cost: estimates.append((tin, tout, cost)))
    assert outcome.ok and len(reserves) == 1
    assert [row[1] for row in estimates] == [0, 10, 20]
    assert estimates[0][2] < estimates[-1][2]
    assert outcome.credits_spent == Decimal("1.500")  # фактические 150 токенов, 10 NC/1000
    assert estimates[-1][2] != outcome.credits_spent
