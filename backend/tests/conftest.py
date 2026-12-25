import psycopg
import pytest

from app.config import get_config, get_secrets


@pytest.fixture(scope="session")
def config():
    return get_config()


@pytest.fixture(scope="session")
def admin():
    """Owner connection, forced read-only so tests cannot change the seeded data."""
    with psycopg.connect(get_secrets().database_admin_url, connect_timeout=30) as conn:
        conn.read_only = True
        conn.autocommit = True
        conn.execute("SET search_path = shop, public")
        yield conn


@pytest.fixture
def readonly():
    with psycopg.connect(get_secrets().database_readonly_url, connect_timeout=30, autocommit=True) as conn:
        yield conn


@pytest.fixture(scope="session")
def query(admin):
    """Run SQL and return all rows."""
    return lambda text, params=None: admin.execute(text, params).fetchall()


@pytest.fixture(scope="session")
def scalar(query):
    return lambda text, params=None: query(text, params)[0][0]
