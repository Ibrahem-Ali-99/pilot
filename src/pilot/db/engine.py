from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def make_engine(url: str, *, pool_size: int = 4) -> AsyncEngine:
    assert url.startswith("postgresql+asyncpg://"), "production driver must be asyncpg"
    return create_async_engine(url, pool_size=pool_size, max_overflow=2, pool_pre_ping=True)
