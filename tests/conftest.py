"""Общие фикстуры тестов NEXUS AI.

Тесты используют фиктивные ответы API и временную SQLite-базу —
реальные платные запросы НЕ выполняются.
"""

from __future__ import annotations

import os
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Optional

import pytest

# --- Окружение до импорта настроек ---
os.environ["BOT_TOKEN"] = "123456789:TESTTOKEN_FOR_TESTS_abcdefabcdef"
os.environ["OWNER_ID"] = "42"
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["PAYMENTS_ENABLED"] = "true"
# Фиктивные ключи — тесты ходят в FakeProvider, а не в сеть
os.environ["OPENAI_API_KEY"] = "test-key-openai-0000000000"
os.environ["GEMINI_API_KEY"] = "test-key-gemini-0000000000"
os.environ["DEEPSEEK_API_KEY"] = "test-key-deepseek-00000000"
os.environ["GROQ_API_KEY"] = "test-key-groq-000000000000"


@pytest.fixture
def settings():
    from app.config import get_settings, reset_settings_cache

    reset_settings_cache()
    s = get_settings()
    yield s
    reset_settings_cache()


@pytest.fixture
async def db(tmp_path, settings):
    """Временная БД с эталонными данными (провайдеры, модели, лимиты)."""
    from app.database.seed import seed_database
    from app.database import seed
    from tests.legacy_seed_fixtures import PROVIDERS_SEED, MODELS_SEED
    from unittest.mock import patch
    from app.database.session import create_session, dispose_db, set_engine

    url = f"sqlite+aiosqlite:///{tmp_path}/test.db"
    set_engine(url)
    from app.database.session import init_db

    await init_db()
    async with create_session() as session:
        # Общие тесты воспроизводят существующую БД со старыми данными.
        with patch.object(seed, "PROVIDERS_SEED", PROVIDERS_SEED), patch.object(seed, "MODELS_SEED", MODELS_SEED):
            await seed_database(session, settings)
    yield url
    await dispose_db()


@pytest.fixture
async def session(db, settings):
    """Открытая сессия БД."""
    from app.database.session import create_session

    async with create_session() as s:
        yield s
        try:
            await s.commit()
        except Exception:  # noqa: BLE001
            await s.rollback()


def make_tg_user(
    user_id: int = 1000,
    username: Optional[str] = "tester",
    first_name: str = "Тест",
) -> SimpleNamespace:
    """Фиктивный aiogram User для репозиториев."""
    return SimpleNamespace(
        id=user_id,
        username=username,
        first_name=first_name,
        last_name=None,
        language_code="ru",
        is_bot=False,
    )


@pytest.fixture
def tg_user_factory():
    return make_tg_user


@pytest.fixture
async def user_factory(session, settings):
    """Создаёт пользователя в БД и возвращает объект User."""

    async def _create(
        user_id: int = 1000,
        plan: str = "free",
        role: str = "user",
        credits: str = "0",
        username: str = "tester",
    ):
        from app.database.models import User

        user = User(
            telegram_id=user_id,
            username=username,
            first_name="Тест",
            role=role,
            plan=plan,
            credits=Decimal(credits),
            created_at=datetime.utcnow(),
            last_active_at=datetime.utcnow(),
        )
        if user_id == settings.owner_id:
            user.role = "owner"
        if plan in ("trial", "premium", "pro"):
            # Платный тариф обязателен со сроком действия
            from datetime import timedelta

            hours = {"trial": 168, "premium": 720, "pro": 720}[plan]
            user.plan_expires_at = datetime.utcnow() + timedelta(hours=hours)
        session.add(user)
        await session.flush()
        await session.commit()
        return user

    return _create


class FakeProvider:
    """Фиктивный AI-провайдер: отдаёт ответ без сетевых запросов."""

    def __init__(self, reply: str = "Привет! Я тестовый ответ.", fail_with=None):
        self.reply = reply
        self.fail_with = fail_with  # ProviderError для имитации ошибок
        self.calls: list = []

    async def chat(self, model, messages, *, max_tokens=2048, timeout=None):
        from app.ai.providers.base import ChatResult, Usage

        self.calls.append((model, messages))
        if self.fail_with is not None:
            raise self.fail_with
        return ChatResult(
            text=self.reply,
            usage=Usage(tokens_in=100, tokens_out=50),
            model_raw=model,
            latency_ms=12.0,
            finish_reason="stop",
        )

    async def list_models(self):
        return ["fake-model"]

    def close(self):
        return None


@pytest.fixture
def fake_provider(monkeypatch):
    """Подменяет получение адаптера провайдера фиктивным."""
    from app.ai import registry

    provider = FakeProvider()
    monkeypatch.setattr(registry, "get_adapter", lambda p, s: provider)
    return provider


@pytest.fixture
def fake_provider_factory(monkeypatch):
    """Фабрика: подставляет FakeProvider с нужным ответом/ошибкой."""

    def _make(reply: str = "Ок", fail_with=None) -> FakeProvider:
        from app.ai import registry

        provider = FakeProvider(reply=reply, fail_with=fail_with)
        monkeypatch.setattr(registry, "get_adapter", lambda p, s: provider)
        return provider

    return _make
