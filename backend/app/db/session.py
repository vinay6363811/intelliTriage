"""Async SQLAlchemy engine and session management."""

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings
from app.db.url import normalize_asyncpg_target

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_session_factory_override: async_sessionmaker[AsyncSession] | None = None


def set_session_factory_override(
    factory: async_sessionmaker[AsyncSession] | None,
) -> async_sessionmaker[AsyncSession] | None:
    """Temporarily override session factory during isolated Postgres integration tests."""
    global _session_factory_override
    previous = _session_factory_override
    _session_factory_override = factory
    return previous


def get_engine() -> AsyncEngine:
    """Return lazily initialized singleton AsyncEngine."""
    global _engine
    if _engine is None:
        settings = get_settings()
        db_url, connect_args = normalize_asyncpg_target(
            settings.DATABASE_URL,
            for_sqlalchemy=True,
            connect_timeout=settings.DB_CONNECT_TIMEOUT_SECONDS,
            command_timeout=settings.DB_COMMAND_TIMEOUT_SECONDS,
        )
        _engine = create_async_engine(
            db_url,
            pool_size=settings.DB_POOL_SIZE,
            max_overflow=settings.DB_MAX_OVERFLOW,
            pool_recycle=settings.DB_POOL_RECYCLE_SECONDS,
            pool_pre_ping=True,
            connect_args=connect_args,
            echo=False,
        )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return lazily initialized async session factory."""
    global _session_factory
    if _session_factory_override is not None:
        return _session_factory_override
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return _session_factory


async def dispose_engine() -> None:
    """Close database connection pool cleanly on application shutdown."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency providing a scoped AsyncSession."""
    session_factory = get_session_factory()
    async with session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
