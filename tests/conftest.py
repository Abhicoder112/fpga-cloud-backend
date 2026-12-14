import pytest

BASE_SETTINGS = {
    "app_env": "test",
    "supabase_url": "https://abcdefghijkl.supabase.co",
    "database_url": "postgresql+asyncpg://fpga_cloud_app:pw@localhost:5432/postgres",
}


@pytest.fixture
def make_settings():
    """Build Settings from explicit values only (ignores any local .env file)."""
    from app.config import Settings

    def _make(**overrides):
        return Settings(_env_file=None, **{**BASE_SETTINGS, **overrides})

    return _make
