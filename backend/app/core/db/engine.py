from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings


def create_session_factories(settings: Settings):
    """Return separate application and authentication session factories."""
    app_engine = create_async_engine(
        settings.app_db_url, pool_pre_ping=True, pool_size=5, max_overflow=5
    )
    auth_engine = create_async_engine(
        settings.auth_db_url, pool_pre_ping=True, pool_size=3, max_overflow=2
    )
    return (
        async_sessionmaker(app_engine, expire_on_commit=False),
        async_sessionmaker(auth_engine, expire_on_commit=False),
    )
