"""Инфраструктурные тесты: запуск, миграции, секреты в логах (п. 25)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_dispatcher_builds():
    """Приложение собирается: бот, роутеры, middleware."""
    from app.main import create_app

    bot, dispatcher = create_app()
    root = dispatcher.sub_routers[0]
    names = [r.name for r in root.sub_routers]
    # Ключевые роутеры присутствуют
    for expected in (
        "start", "chat", "vision", "documents", "payments",
        "support", "profile", "subscriptions",
        "admin_dashboard", "admin_users", "admin_support",
        "admin_providers", "admin_limits", "admin_broadcast",
    ):
        assert expected in names, expected
    assert len(names) >= 15


def test_alembic_upgrade_head(tmp_path):
    """Миграции применяются к чистой базе."""
    db_path = tmp_path / "mig.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path}"
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    import sqlite3

    con = sqlite3.connect(db_path)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "users" in tables
    assert "plan_limits" in tables
    assert "support_tickets" in tables
    assert "alembic_version" in tables


def test_redact_masks_secrets():
    """25. Секреты маскируются в логах."""
    from app.core.logging import redact

    token = "123456789:AAEabcdefghijklmnopqrstuvwxyz123456"
    assert token not in redact(f"bot token: {token}")
    assert "***" in redact(f"bot token: {token}")

    api_key = "sk-abcdefghijklmnop123456"
    assert api_key not in redact(f"key={api_key}")

    bearer = "Bearer qwertyuiopasdfgh"
    assert bearer not in redact(f"header: {bearer}")

    explicit = 'api_key: "supersecretvalue123"'
    assert "supersecretvalue123" not in redact(explicit)


def test_logging_filter_masks_in_records(caplog):
    """Фильтр логов применяется при реальной записи."""
    from app.core.logging import SecretRedactFilter

    logger = logging.getLogger("test.secrets")
    logger.addFilter(SecretRedactFilter())
    token = "555666777:AAEsupersecrettokenvaluehere123456"

    with caplog.at_level(logging.INFO, logger="test.secrets"):
        logger.info("using token %s now", token)

    assert token not in caplog.text
    assert "***TG_TOKEN***" in caplog.text


async def test_monitoring_returns_real_data(session, user_factory, settings):
    """Мониторинг: реальные показатели или «Нет данных», без выдуманных значений."""
    from app.services import monitoring as mon

    proc = mon.process_stats()
    assert proc["uptime_s"] > 0
    assert 0 <= proc["cpu_percent"] <= 100
    assert proc["ram_total_mb"] > 0
    assert proc["disk_total_gb"] > 0

    # GPU: либо реальные данные, либо None (нет данных)
    gpu = mon.gpu_info()
    if gpu is not None:
        assert "name" in gpu and gpu["mem_total_mb"] > 0

    text = await mon.full_monitoring(session)
    assert "uptime_s" in text["process"]
    assert text["gpu"] is None or "name" in text["gpu"]
    # БД отвечает либо «Нет данных» (None)
    assert text["db_latency_ms"] is None or text["db_latency_ms"] >= 0
    assert isinstance(text["pending_tickets"], int)


async def test_seed_idempotent(session, settings):
    """Сидирование можно запускать повторно без дублей."""
    from sqlalchemy import func, select

    from app.database.models import AIModel, PlanLimit, Provider
    from app.database.seed import seed_database

    p1 = int((await session.execute(select(func.count(Provider.id)))).scalar())
    m1 = int((await session.execute(select(func.count(AIModel.id)))).scalar())
    l1 = int((await session.execute(select(func.count(PlanLimit.plan)))).scalar())

    await seed_database(session, settings)

    p2 = int((await session.execute(select(func.count(Provider.id)))).scalar())
    m2 = int((await session.execute(select(func.count(AIModel.id)))).scalar())
    l2 = int((await session.execute(select(func.count(PlanLimit.plan)))).scalar())

    assert (p1, m1, l1) == (p2, m2, l2)
    assert p1 >= 7          # провайдеры подключены
    assert m1 >= 8          # модели с подтверждёнными ID
    assert l1 == 5          # FREE/TRIAL/PREMIUM/PRO/OWNER


async def test_plan_limits_match_spec(session):
    """Лимиты по тарифам соответствуют спецификации."""
    from app.database.models import PlanLimit

    free = await session.get(PlanLimit, "free")
    assert free.messages == 20 and free.photo == 2 and free.docs == 1
    assert free.video == 0 and free.music == 1 and free.model3d == 0

    trial = await session.get(PlanLimit, "trial")
    assert trial.messages == 50 and trial.photo == 5 and trial.docs == 3

    premium = await session.get(PlanLimit, "premium")
    assert premium.messages == 100 and premium.photo == 15 and premium.docs == 10

    pro = await session.get(PlanLimit, "pro")
    assert pro.messages == 250 and pro.photo == 30 and pro.docs == 25

    owner = await session.get(PlanLimit, "owner")
    assert owner.messages == -1 and owner.video == -1  # ∞


def test_no_secrets_in_source():
    """Секреты не хранятся в исходном коде."""
    secret_patterns = ("AAE", "sk-ant", "AIza")
    checked = 0
    for path in (REPO_ROOT / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for pattern in secret_patterns:
            # Допускаем упоминания в комментариях/проверках, но не настоящие ключи
            for line in text.splitlines():
                if pattern in line and "test" not in line.lower() and "#" not in line:
                    # Похоже на настоящий ключ в коде
                    if len(line.strip()) > 40:
                        raise AssertionError(f"Возможный секрет в {path}: {line.strip()[:60]}")
        checked += 1
    assert checked > 30
