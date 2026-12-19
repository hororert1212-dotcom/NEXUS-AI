"""Интеграционные тесты AI-чата: история, ошибки API, кредиты.

Используются фиктивные ответы API — реальные платные запросы
не выполняются (п. 21–25 чек-листа).
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.ai.providers.base import ProviderError, ProviderErrorKind
from app.services import chat_service
from app.services import limits as limits_service


async def _messages_used(session, user_id: int) -> int:
    from sqlalchemy import select

    from app.database.models import LimitPeriod

    row = (
        await session.execute(
            select(LimitPeriod).where(LimitPeriod.user_id == user_id)
        )
    ).scalar_one_or_none()
    return int(row.messages_used) if row else 0


async def test_basic_chat_flow(session, user_factory, settings, fake_provider):
    """Базовый диалог: ответ получен, лимит списан, история сохранена."""
    user = await user_factory(user_id=1500, credits="1000")
    outcome = await chat_service.handle_text(
        session, user, settings, "Привет! Как дела?"
    )
    assert outcome.ok is True
    assert outcome.text == "Привет! Я тестовый ответ."
    assert outcome.model is not None

    # Лимит зарезервирован
    assert await _messages_used(session, user.telegram_id) == 1

    # История: user + assistant
    from app.database.repositories import dialogs as dialogs_repo

    dialog = await dialogs_repo.get_active_dialog(session, user.telegram_id)
    history = await dialogs_repo.get_history(session, dialog.id)
    assert [m.role for m in history] == ["user", "assistant"]
    assert history[0].content == "Привет! Как дела?"
    assert history[1].content == "Привет! Я тестовый ответ."

    # Статистика записана
    from sqlalchemy import select

    from app.database.models import RequestStat

    stats = list(
        (await session.execute(select(RequestStat))).scalars()
    )
    assert len(stats) == 1
    assert stats[0].status == "ok"
    assert stats[0].kind == "chat"


async def test_dialog_history_context(session, user_factory, settings, fake_provider):
    """24. Сохранение истории диалога и передача контекста провайдеру."""
    user = await user_factory(user_id=1501, credits="1000")
    await chat_service.handle_text(session, user, settings, "Меня зовут Аня")
    await chat_service.handle_text(session, user, settings, "Как меня зовут?")

    # Провайдер получил контекст (system + 2 реплики + новый запрос)
    model, messages = fake_provider.calls[-1]
    roles = [m.role for m in messages]
    assert roles[0] == "system"
    assert "Меня зовут Аня" in [m.content for m in messages if m.role == "user"]
    assert roles[-1] == "user"

    # В БД 4 сообщения
    from app.database.repositories import dialogs as dialogs_repo

    dialog = await dialogs_repo.get_active_dialog(session, user.telegram_id)
    history = await dialogs_repo.get_history(session, dialog.id)
    assert len(history) == 4


async def test_api_unavailable_refunds(
    session, user_factory, settings, fake_provider_factory
):
    """21. Недоступность API: лимит и кредиты возвращаются."""
    from app.ai.providers.base import ProviderError, ProviderErrorKind

    fake_provider_factory(
        fail_with=ProviderError(ProviderErrorKind.UNAVAILABLE, "connect refused")
    )
    user = await user_factory(user_id=1502, credits="1000")
    outcome = await chat_service.handle_text(session, user, settings, "Тест")
    assert outcome.ok is False
    assert outcome.error_kind == "unavailable"
    assert "недоступна" in (outcome.user_error or "")

    # Лимит возвращён
    assert await _messages_used(session, user.telegram_id) == 0

    # Ошибка записана в статистику
    from sqlalchemy import select

    from app.database.models import RequestStat

    stats = list((await session.execute(select(RequestStat))).scalars())
    assert len(stats) == 1
    assert stats[0].status == "error"
    assert stats[0].error_kind == "unavailable"


async def test_timeout_refunds(
    session, user_factory, settings, fake_provider_factory
):
    """22. Таймаут запроса: возврат резервов и дружелюбное сообщение."""
    fake_provider_factory(
        fail_with=ProviderError(ProviderErrorKind.TIMEOUT, "timed out")
    )
    user = await user_factory(user_id=1503, credits="1000")
    outcome = await chat_service.handle_text(session, user, settings, "Тест")
    assert outcome.ok is False
    assert outcome.error_kind == "timeout"
    assert "таймаут" in (outcome.user_error or "").lower()
    assert await _messages_used(session, user.telegram_id) == 0


async def test_credits_charged_on_paid_model(
    session, user_factory, settings, fake_provider_factory
):
    """Списание AI-кредитов по факту использования платной модели."""
    fake_provider_factory(reply="Ответ")
    user = await user_factory(user_id=1504, plan="premium", credits="60000")

    # Делаем модель платной с ценой
    from sqlalchemy import select

    from app.database.models import AIModel

    model = (
        await session.execute(
            select(AIModel).where(AIModel.slug == "gemini-3.6-flash")
        )
    ).scalar_one()
    model.is_free = False
    model.enabled = True
    await session.commit()

    outcome = await chat_service.handle_text(
        session, user, settings, "Привет",
        preferred_slug="gemini-3.6-flash",
    )
    assert outcome.ok is True

    await session.refresh(user)
    # usage 100 вход / 50 выход при 1.5/7.5 за 1М:
    # ($0.00015 + $0.000375) = $0.000525 -> 52.5 NC
    expected = Decimal("52.500")
    assert Decimal(user.credits) == Decimal("60000") - expected
    assert outcome.credits_spent == expected


async def test_insufficient_credits(session, user_factory, settings, fake_provider_factory):
    """Недостаточно кредитов: отказ и возврат лимита."""
    fake_provider_factory(reply="Ответ")
    from sqlalchemy import select

    from app.database.models import AIModel

    model = (
        await session.execute(
            select(AIModel).where(AIModel.slug == "gemini-3.6-flash")
        )
    ).scalar_one()
    model.is_free = False
    await session.commit()

    user = await user_factory(user_id=1505, plan="premium", credits="1")
    outcome = await chat_service.handle_text(
        session, user, settings, "Привет",
        preferred_slug="gemini-3.6-flash",
    )
    assert outcome.ok is False
    assert outcome.error_kind == "insufficient_credits"
    assert await _messages_used(session, user.telegram_id) == 0
    await session.refresh(user)
    assert Decimal(user.credits) == Decimal("1")


async def test_free_plan_denied_paid_model(session, user_factory, settings):
    """4. Отказ FREE в доступе к платной модели."""
    from app.ai import registry

    user = await user_factory(user_id=1506, plan="free")
    from sqlalchemy import select

    from app.database.models import AIModel

    model = (
        await session.execute(
            select(AIModel).where(AIModel.slug == "gpt-6-luna")
        )
    ).scalar_one()
    with pytest.raises(registry.ModelAccessError) as exc:
        registry.ensure_access(model, "free")
    assert "FREE" in str(exc.value) or "тариф" in str(exc.value)


async def test_no_model_configured(session, user_factory, settings, monkeypatch):
    """Когда ни одна модель не настроена — понятное сообщение, не падение."""
    from app.ai import registry

    async def _no_models(*args, **kwargs):
        return []

    monkeypatch.setattr(registry, "usable_models", _no_models)
    # Также гасим причину «ключи не настроены»
    from app.config import Settings

    settings_copy = settings.model_copy(update={"openai_api_key": None,
                                                "gemini_api_key": None,
                                                "deepseek_api_key": None})
    user = await user_factory(user_id=1507)
    outcome = await chat_service.handle_text(session, user, settings_copy, "Привет")
    assert outcome.ok is False
    assert outcome.error_kind == "no_model"
    assert outcome.user_error


async def test_vision_flow(session, user_factory, settings, fake_provider):
    """23. Анализ фотографии мультимодальной моделью."""
    user = await user_factory(user_id=1508, plan="premium", credits="60000")
    outcome = await chat_service.handle_vision(
        session, user, settings,
        image_b64="aGVsbG8=",
        mime="image/jpeg",
        prompt="Что на картинке?",
    )
    assert outcome.ok is True
    assert outcome.text

    # Лимит фото списан
    from sqlalchemy import select

    from app.database.models import LimitPeriod

    row = (
        await session.execute(
            select(LimitPeriod).where(LimitPeriod.user_id == 1508)
        )
    ).scalar_one()
    assert row.photo_used == 1

    # Запрос содержал изображение
    _model, messages = fake_provider.calls[-1]
    content = messages[-1].content
    assert isinstance(content, list)
    assert any(p.type == "image" for p in content)


async def test_limit_exceeded_message(session, user_factory, settings, fake_provider):
    """Сообщение об исчерпании лимита с временем восстановления."""
    user = await user_factory(user_id=1509)
    # Исчерпываем FREE-лимит
    for _ in range(20):
        await limits_service.reserve(session, user.telegram_id, "free", "messages")
    await session.commit()

    outcome = await chat_service.handle_text(session, user, settings, "Ещё раз")
    assert outcome.ok is False
    assert outcome.error_kind == "limit_exceeded"
    assert "Лимит" in (outcome.user_error or "")
    assert "Восстановление" in (outcome.user_error or "")
