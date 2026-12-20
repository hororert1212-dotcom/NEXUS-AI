"""Запуск из корня проекта: python -m scripts.configure_qwen (бот остановлен)."""
import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.ai import registry
from app.config import get_settings
from app.database.models import Provider
from app.database.session import create_session, dispose_db, set_engine
from app.services.qwen_setup import configure_qwen


async def main():
    settings = get_settings()
    url = make_url(settings.database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        raise ValueError("Скрипт поддерживает только существующую файловую SQLite-базу")
    path = Path(url.database).resolve()
    if not path.is_file():
        raise ValueError("Файл базы из DATABASE_URL не найден")
    set_engine(settings.database_url)
    async with create_session() as session:
        provider = (await session.execute(select(Provider).where(Provider.name == "ollama"))).scalar_one_or_none()
        if provider is None or not provider.enabled:
            raise ValueError("Ollama отсутствует или выключена")
        adapter = registry.get_adapter(provider, settings)
        try:
            installed = set(await adapter.list_models())
        finally:
            await adapter.aclose()
            registry.clear_adapters()
        if not {"qwen2.5:1.5b", "qwen2.5:3b"}.issubset(installed):
            raise ValueError("Ollama не сообщает обе модели; дождитесь окончания загрузки")
        backup = path.with_name(f"{path.stem}-backup-{datetime.now():%Y%m%d-%H%M%S-%f}.db")
        with sqlite3.connect(path) as src, sqlite3.connect(backup) as dest:
            src.backup(dest)
        print(f"Резервная копия: {backup}")
        await configure_qwen(session, settings.owner_id, installed)
        await session.commit()
        print("Готово: Qwen2.5 1.5B по умолчанию; Qwen2.5 3B добавлена.")
    await dispose_db()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        print(f"Настройка не завершена: {exc}")
        raise SystemExit(1)
