"""Point the app at a separate test database before anything imports app.db."""
import os
import re

import psycopg
import pytest

BASE = os.environ.get("DATABASE_URL", "postgresql+psycopg://invoicelens:invoicelens@db:5432/invoicelens")
TEST_URL = BASE.rsplit("/", 1)[0] + "/invoicelens_test"
os.environ["DATABASE_URL"] = TEST_URL
# a separate Redis database too: test metrics counters, locks and jobs must never mix with the app's
# and no log file: docker compose gives the api service one (./logs/api.log), and test runs
# started from that service must not fill the real logs
os.environ["LOG_FILE"] = ""
os.environ["REDIS_URL"] = re.sub(r"(/\d*)?$", "/15", os.environ.get("REDIS_URL", "redis://redis:6379/0"), count=1)


def _db_available() -> bool:
    try:
        with psycopg.connect(BASE.replace("+psycopg", ""), autocommit=True, connect_timeout=2) as c:
            if not c.execute("SELECT 1 FROM pg_database WHERE datname='invoicelens_test'").fetchone():
                c.execute("CREATE DATABASE invoicelens_test")
        return True
    except Exception:
        return False


DB_AVAILABLE = _db_available()
if os.environ.get("REQUIRE_DB") and not DB_AVAILABLE:  # CI: database tests must run, never skip
    raise RuntimeError("REQUIRE_DB is set but Postgres is not reachable at " + BASE.split("@")[-1])


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    """Tests sign up many accounts from one 'client': start each test with fresh counters."""
    try:
        from app.jobs import redis_conn
        r = redis_conn()
        for k in r.scan_iter("ratelimit:*"):
            r.delete(k)
    except Exception:  # noqa: BLE001  no Redis: the rate limiter fails open anyway
        pass
    yield


@pytest.fixture(autouse=True)
def _every_document_is_an_invoice(monkeypatch):
    """The invoice check never calls the real model in tests; test_invoice_check.py sets its answers."""
    from app.ai import classifier
    monkeypatch.setattr(classifier, "generate_json", lambda *a, **k: {
        "document_type": "invoice", "contains_invoice": True, "confidence": 0.99})


@pytest.fixture
def db_session():
    if not DB_AVAILABLE:
        pytest.skip("Postgres not available")
    from app.db import Base, SessionLocal, engine, init_db
    init_db()
    s = SessionLocal()
    yield s
    s.close()
    with engine.begin() as conn:
        for t in reversed(Base.metadata.sorted_tables):
            conn.execute(t.delete())
