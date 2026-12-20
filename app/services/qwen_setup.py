"""Явная настройка двух локальных моделей Qwen без удаления данных."""
from sqlalchemy import select

from app.database.models import AIModel, Dialog, Provider, User


async def configure_qwen(session, owner_id: int, installed: set[str]) -> None:
    """Настраивает реестр в одной транзакции; commit выполняет вызывающий код."""
    required = {"qwen2.5:1.5b", "qwen2.5:3b"}
    if not required.issubset(installed):
        raise ValueError("Обе модели должны быть скачаны в подключённой Ollama")
    provider = (await session.execute(select(Provider).where(Provider.name == "ollama"))).scalar_one_or_none()
    small = (await session.execute(select(AIModel).where(AIModel.slug == "qwen2.5:1.5b"))).scalar_one_or_none()
    large = (await session.execute(select(AIModel).where(AIModel.slug == "qwen2.5:3b"))).scalar_one_or_none()
    if provider is None or not provider.enabled:
        raise ValueError("Подключение Ollama отсутствует или выключено")
    if small is None or small.provider_id != provider.id or not small.enabled:
        raise ValueError("Qwen 1.5B отсутствует, выключена или привязана не к Ollama")
    if large is not None and large.provider_id != provider.id:
        raise ValueError("Qwen 3B уже привязана к другому провайдеру; настройки не изменены")
    if large is None:
        session.add(AIModel(
            provider_id=provider.id, slug="qwen2.5:3b", display_name="Qwen2.5 3B",
            description="Локальная модель Ollama", category="text", capabilities="text",
            is_free=small.is_free, allowed_plans=small.allowed_plans,
            price_in=0, price_out=0, enabled=True, status="unconfigured", priority=100,
        ))
    else:
        large.enabled = True
    small.display_name = "Qwen2.5 1.5B"
    defaults = (await session.execute(select(AIModel).where(AIModel.is_default.is_(True)))).scalars().all()
    for model in defaults:
        model.is_default = False
    small.is_default = True
    # Существующие явно выбранные модели не меняем; AUTO владельца заменяем.
    owner = await session.get(User, owner_id)
    if owner and owner.active_dialog_id:
        dialog = await session.get(Dialog, owner.active_dialog_id)
        if dialog and dialog.user_id == owner_id and dialog.model_slug is None:
            dialog.model_slug = small.slug
    await session.flush()
