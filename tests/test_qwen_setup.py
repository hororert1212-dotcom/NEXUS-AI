from sqlalchemy import select
import pytest
from app.database.models import AIModel, Provider
from app.database.repositories.dialogs import create_dialog
from app.services.qwen_setup import configure_qwen


async def test_qwen_setup_and_new_dialog(session, user_factory):
    owner = await user_factory(user_id=42, credits="1000")
    provider = (await session.execute(select(Provider).where(Provider.name == "ollama"))).scalar_one()
    provider.enabled = True
    session.add(AIModel(provider_id=provider.id, slug="qwen2.5:1.5b", display_name="Qwen2.5", enabled=True))
    await session.flush()
    await configure_qwen(session, 42, {"qwen2.5:1.5b", "qwen2.5:3b"})
    large = (await session.execute(select(AIModel).where(AIModel.slug == "qwen2.5:3b"))).scalar_one()
    assert large.provider_id == provider.id and large.enabled
    dialog = await create_dialog(session, owner.telegram_id)
    assert dialog.model_slug == "qwen2.5:1.5b"
    await configure_qwen(session, 42, {"qwen2.5:1.5b", "qwen2.5:3b"})
    assert len((await session.execute(select(AIModel).where(AIModel.slug == "qwen2.5:3b"))).scalars().all()) == 1


async def test_qwen_setup_fails_without_download(session):
    with pytest.raises(ValueError):
        await configure_qwen(session, 42, {"qwen2.5:1.5b"})
    assert (await session.execute(select(AIModel).where(AIModel.slug == "qwen2.5:3b"))).scalar_one_or_none() is None


async def test_main_menu_shows_only_current_users_last_speed(session, user_factory, settings):
    from app.database.models import RequestStat
    from app.handlers.start import menu_text
    user = await user_factory(user_id=8181, credits="1000")
    session.add_all([
        RequestStat(user_id=user.telegram_id, model_slug="example", kind="chat", status="ok", latency_ms=10000, tokens_out=100),
        RequestStat(user_id=9999, model_slug="other", kind="chat", status="ok", latency_ms=1000, tokens_out=100),
    ])
    await session.flush()
    text = await menu_text(session, user, settings)
    assert "≈ 10.0 токенов/с" in text
    assert "100.0 токенов/с" not in text
