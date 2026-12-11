"""Backend test suite configuration and PostgreSQL integration fixtures."""

import os
from collections.abc import AsyncGenerator

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.event_bus import event_bus
from app.db.base import Base
from app.db.session import dispose_engine, set_session_factory_override
from app.models import *  # noqa: F401, F403
from app.models.organization import (
    LEGACY_ORG_ID,
    LEGACY_ORG_NAME,
    LEGACY_ORG_SLUG,
    Organization,
)


def _test_dsn() -> str:
    return os.environ.get("TEST_DATABASE_URL") or get_settings().TEST_DATABASE_URL


async def _resolve_postgres_dsn() -> str | None:
    """Return reachable asyncpg DSN, falling back to IPv4 127.0.0.1 for Windows localhost."""
    configured = _test_dsn()
    candidates = [configured]
    if "://localhost:" in configured or "@localhost:" in configured or "@localhost/" in configured:
        candidates.append(configured.replace("@localhost", "@127.0.0.1").replace("://localhost", "://127.0.0.1"))
    for async_dsn in candidates:
        raw_dsn = async_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
        try:
            conn = await asyncpg.connect(raw_dsn, timeout=2.0)
            await conn.close()
            return async_dsn
        except Exception:
            continue
    return None


@pytest_asyncio.fixture
async def pg_session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    """Provide an isolated PostgreSQL schema and session factory for concurrency tests."""
    reachable_dsn = await _resolve_postgres_dsn()
    if reachable_dsn is None:
        pytest.skip("PostgreSQL TEST_DATABASE_URL is not reachable on this host")

    await event_bus.stop()
    previous_bus_dsn = event_bus.set_dsn_override(reachable_dsn)

    engine = create_async_engine(reachable_dsn, echo=False, pool_size=12, max_overflow=8)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    previous_factory_override = set_session_factory_override(factory)
    async with factory() as seed_session:
        seed_session.add(
            Organization(
                id=LEGACY_ORG_ID,
                name=LEGACY_ORG_NAME,
                slug=LEGACY_ORG_SLUG,
                status="active",
                is_default=True,
                onboarding_completed=True,
                profile={"seeded": True},
                settings={},
            )
        )
        await seed_session.commit()
    try:
        yield factory
    finally:
        set_session_factory_override(previous_factory_override)
        await event_bus.stop()
        event_bus.set_dsn_override(previous_bus_dsn)
        await dispose_engine()
        await engine.dispose()


@pytest_asyncio.fixture
async def pg_db(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    """Provide an isolated PostgreSQL schema session per integration test."""
    async with pg_session_factory() as session:
        yield session
