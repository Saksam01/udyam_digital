import os
import sys

os.environ.setdefault("ID_VALIDATION_MODE", "mock")
os.environ.setdefault("AS_OF_DATE", "2026-07-15")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import uuid
import pytest

os.environ.setdefault("KYC_VAULT_KEY", "q1b2s7ql0yJ0lC2Vxk7mH5n4mT5p8b0Hc3s1v6Gm9dE=")


@pytest.fixture(autouse=True)
def database(monkeypatch):
    """Tests use SQLite, or PostgreSQL when TEST_DATABASE_URL is set. There each test gets its own schema."""
    base = os.getenv("TEST_DATABASE_URL")
    if not base:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        yield
        return
    import psycopg
    from udyam import store
    name = "test_" + uuid.uuid4().hex
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {name}")
        monkeypatch.setenv("DATABASE_URL", f"{base}{'&' if '?' in base else '?'}options=-csearch_path%3D{name}")
        store.reset_connection()
        yield
        store.reset_connection()
        c.execute(f"DROP SCHEMA {name} CASCADE")
