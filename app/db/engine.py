from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import settings


async_engine = create_async_engine(settings.DATABASE_URL, pool_pre_ping=True)


SessionLocal = async_sessionmaker(async_engine, expire_on_commit=False)
