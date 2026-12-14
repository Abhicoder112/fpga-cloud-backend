import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

APP_URL = os.getenv("TEST_DATABASE_URL")
ADMIN_URL = os.getenv("TEST_ADMIN_DATABASE_URL")
SSL_MODE = os.getenv("TEST_DATABASE_SSL_MODE", "require")


def pytest_collection_modifyitems(items):
    for item in items:
        if "integration" in str(item.fspath):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(autouse=True)
def _require_database():
    if not APP_URL or not ADMIN_URL:
        pytest.skip("TEST_DATABASE_URL and TEST_ADMIN_DATABASE_URL are not set")


@pytest_asyncio.fixture
async def db(make_settings):
    from app.db.session import Database

    database = Database(make_settings(database_url=APP_URL, database_ssl_mode=SSL_MODE))
    yield database
    await database.dispose()


@pytest_asyncio.fixture
async def admin():
    engine = create_async_engine(ADMIN_URL, connect_args={"ssl": SSL_MODE})
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def make_user(admin):
    created: list[str] = []

    async def _make() -> str:
        user_id = str(uuid.uuid4())
        async with admin.begin() as conn:
            await conn.execute(text("INSERT INTO auth.users (id) VALUES (:id)"), {"id": uuid.UUID(user_id)})
        created.append(user_id)
        return user_id

    yield _make
    async with admin.begin() as conn:  # ON DELETE CASCADE removes projects, devices, commands
        for user_id in created:
            await conn.execute(text("DELETE FROM auth.users WHERE id = :id"), {"id": uuid.UUID(user_id)})
