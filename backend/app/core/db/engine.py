from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.core.config import Settings


def build_engine(url: str, *, pool_size: int = 5, max_overflow: int = 5) -> AsyncEngine:
    return create_async_engine(
        url,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=max_overflow,
    )


def build_session_factory(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)


def create_session_factories(settings: Settings):
    """Return separate application and authentication session factories."""
    app_engine = build_engine(settings.app_db_url, pool_size=5, max_overflow=5)
    auth_engine = build_engine(settings.auth_db_url, pool_size=3, max_overflow=2)
    return (
        build_session_factory(app_engine),
        build_session_factory(auth_engine),
    )
