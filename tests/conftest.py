"""Test setup.

Tests run against a real PostgreSQL database (default: marketmesh_test) because the
behaviour we care most about (row locks, unique-index waits, CHECK constraints) is
PostgreSQL's. Override with TEST_DATABASE_URL.
"""
import os
import uuid

TEST_DB_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/marketmesh_test"
)
os.environ["DATABASE_URL"] = TEST_DB_URL  # must be set before app modules are imported

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _schema():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield
    engine.dispose()


@pytest.fixture(autouse=True)
def _clean_tables():
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE idempotency_keys, ledger_entries, transactions, accounts CASCADE"))
    yield


@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def key() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def make_account(client):
    def _make(name="Alice", currency="INR", balance=0):
        r = client.post("/api/accounts", json={"owner_name": name, "currency": currency})
        assert r.status_code == 201, r.text
        acct = r.json()
        if balance:
            r = client.post("/api/deposits", json={"account_id": acct["id"], "amount": balance},
                            headers={"Idempotency-Key": key()})
            assert r.status_code == 201, r.text
        return acct
    return _make


@pytest.fixture
def balance(client):
    def _balance(account_id):
        r = client.get(f"/api/accounts/{account_id}")
        assert r.status_code == 200, r.text
        return r.json()["balance"]
    return _balance
