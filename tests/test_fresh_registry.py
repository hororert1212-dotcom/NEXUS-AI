"""Начальная конфигурация без старых реестров и проверка сохранности архивных записей."""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database.models import Base, AIModel, Provider
from app.database.seed import seed_database


async def test_fresh_database_seeds_only_polza_and_preserves_existing(settings):
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        await seed_database(session, settings)
        providers = list((await session.execute(select(Provider))).scalars())
        assert [p.name for p in providers] == ['polza']
        assert not list((await session.execute(select(AIModel))).scalars())
        old = Provider(name='legacy', display_name='Старый', kind='openai_compatible', base_url='https://example.invalid', enabled=False)
        session.add(old)
        await session.flush()
        session.add(AIModel(provider_id=old.id, slug='legacy/model', display_name='Старая', category='text', capabilities='text'))
        await session.flush()
        await seed_database(session, settings)
        assert (await session.execute(select(Provider).where(Provider.name == 'legacy'))).scalar_one().id == old.id
        assert (await session.execute(select(AIModel).where(AIModel.slug == 'legacy/model'))).scalar_one()
        assert len(list((await session.execute(select(Provider))).scalars())) == 2
    await engine.dispose()
