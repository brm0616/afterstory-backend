import os
import subprocess

os.environ.setdefault("JWT_SIGNING_KEY", "test-signing-key-for-pytest")

import pytest
from httpx import AsyncClient, ASGITransport
from app.main import create_app


@pytest.fixture
async def client():
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# ---------------------------------------------------------------------------
# Test database fixture — session-scoped, only used by DB tests that request it
# ---------------------------------------------------------------------------

TEST_DB_NAME = "afterstory_test"
TEST_DATABASE_URL = (
    f"postgresql+psycopg://afterstory:afterstory@localhost:5432/{TEST_DB_NAME}"
)


@pytest.fixture(scope="session")
def test_db():
    """
    Session-scoped fixture that:
    1. Ensures the afterstory_test database exists.
    2. Points app.db.base.engine at it via DATABASE_URL env var.
    3. Runs `alembic upgrade head` against it once.
    Tests that need the DB schema must request this fixture explicitly.
    """
    # (a) Ensure afterstory_test exists — CREATE DATABASE IF NOT EXISTS equivalent
    subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "postgres",
            "psql",
            "-U",
            "afterstory",
            "-c",
            f"CREATE DATABASE {TEST_DB_NAME};",
        ],
        capture_output=True,
        # Ignore error if DB already exists
    )

    # (b) Point app engine at the test DB BEFORE any import of app.db.base engine
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL

    # Recreate engine pointing at test DB by reloading the module
    import app.db.base as db_base

    db_base.engine.sync_engine.dispose()

    # Rebuild engine from env
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )

    new_engine = create_async_engine(TEST_DATABASE_URL, echo=False)
    # WARNING: Tests must always access the engine via `db_base.engine` (module
    # reference), NEVER via `from app.db.base import engine`. An import-time
    # capture binds the *pre-swap* dev engine and would silently run assertions
    # against the development database instead of the test database.
    db_base.engine = new_engine
    db_base.AsyncSessionLocal = async_sessionmaker(
        bind=new_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    # (c) Run alembic upgrade head against test DB
    env = os.environ.copy()
    env["DATABASE_URL"] = TEST_DATABASE_URL
    result = subprocess.run(
        ["alembic", "upgrade", "head"],
        capture_output=True,
        text=True,
        env=env,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"alembic upgrade head failed:\n{result.stdout}\n{result.stderr}"
        )

    yield

    # Teardown: dispose engine (don't drop DB — keep it for inspection)
    import asyncio

    asyncio.run(new_engine.dispose())
