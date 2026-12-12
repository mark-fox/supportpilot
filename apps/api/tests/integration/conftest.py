import asyncio
import os
import sys
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    create_async_engine,
)

from app.models import Base


def pytest_asyncio_loop_factories():
    """Configure a psycopg-compatible event loop."""

    if sys.platform == "win32":
        return {"selector": asyncio.SelectorEventLoop}

    return {"default": asyncio.new_event_loop}


@pytest_asyncio.fixture
async def database_session() -> AsyncIterator[AsyncSession]:
    """Provide an isolated PostgreSQL database session."""

    database_url = os.environ.get("TEST_DATABASE_URL")

    if not database_url:
        pytest.skip("TEST_DATABASE_URL is not configured.")

    parsed_url = make_url(database_url)

    if parsed_url.drivername != "postgresql+psycopg" or parsed_url.database != "supportpilot_test":
        pytest.fail(
            "Integration tests must use the supportpilot_test PostgreSQL database.",
        )

    engine = create_async_engine(database_url)

    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        async with engine.connect() as connection:
            transaction = await connection.begin()

            try:
                async with AsyncSession(
                    bind=connection,
                    expire_on_commit=False,
                    join_transaction_mode="create_savepoint",
                ) as session:
                    yield session
            finally:
                await transaction.rollback()

    finally:
        await engine.dispose()
