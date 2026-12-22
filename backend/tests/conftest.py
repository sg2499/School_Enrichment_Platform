"""Shared pytest fixtures: an isolated in-memory SQLite DB per test session,
with app.database.get_db overridden so the FastAPI app under test never
touches a real DATABASE_URL. Mirrors the pattern CI's backend-tests job
expects (see .github/workflows/ci.yml).
"""
import os

# Must be set before app.core.config is imported (it reads env vars at
# module load time) -- TestClient talks to the app over plain http://, and
# a Secure-flagged cookie is silently dropped by the client on an insecure
# origin, which would otherwise break every cookie-authenticated test here.
os.environ.setdefault("COOKIE_SECURE", "false")
# 32 bytes or more: PyJWT warns about a shorter HS256 key (RFC 7518 3.2).
os.environ.setdefault("SECRET_KEY", "test-secret-for-the-suite-only-0123456789")
# TOTP secrets are Fernet-encrypted at rest (app/core/totp_crypto.py).
# Tests don't set ENVIRONMENT, so config.py treats them as production and
# refuses the public dev key -- this is a separate, test-only key.
os.environ.setdefault("TOTP_ENCRYPTION_KEY", "9tU2qGEj4EMXW66H5xHqQGDIB5QHBs7WkHrZd5hFh7w=")

import re

import bcrypt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.rate_limit import limiter
from app.database import Base, get_db
from app.main import app

# --- Fast password hashing, for the tests only (22 Dec 2026) ------------------
# bcrypt is slow on purpose: about a quarter of a second a password at the 12
# rounds Krama uses. That was about 20 of the suite's 24 minutes. Here
# the same bcrypt runs at its 4-round minimum, and the hash keeps the label it
# was asked for ("$2b$12$...", "$2b$08$..."), so a test that reads the rounds
# off a hash still checks what the app asked for, and a right or wrong
# password is still told apart. Nothing in app/ knows about this; the real
# cost is checked in tests/test_password_cost.py, in a process without it.
#
# It has to come after `app.main` is imported: passlib tests its bcrypt
# against known hashes when it is first used, which that import does.
_REAL_HASHPW = bcrypt.hashpw
_BCRYPT_CONFIG = re.compile(rb"^\$2[aby]\$(\d\d)\$[./A-Za-z0-9]{22}")


def _hashpw_at_the_minimum(password: bytes, salt: bytes) -> bytes:
    config = _BCRYPT_CONFIG.match(salt)
    if config is None:
        return _REAL_HASHPW(password, salt)
    asked = config.group(0)
    quick = asked[:4] + b"04" + asked[6:]
    return asked + _REAL_HASHPW(password, quick)[len(quick):]


bcrypt.hashpw = _hashpw_at_the_minimum

# A-027, 25 Nov 2026: the suite ran on SQLite and only SQLite, so row locks,
# cascades and every race in A-016 were invisible to it -- a difference
# between the two databases was first met on production. The default is
# unchanged, so nothing about an ordinary run differs; set
# TEST_DATABASE_URL to a Postgres URL to run the same suite there.
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "sqlite:///:memory:")
_IS_SQLITE = TEST_DATABASE_URL.startswith("sqlite")

# StaticPool is required for an in-memory SQLite DB in tests: without it,
# every new connection opens its own separate, empty in-memory database
# (SQLite's :memory: is per-connection by default), so the schema created
# in the _create_schema fixture below would be invisible to the connection
# the app itself uses. StaticPool forces every checkout to reuse the same
# single underlying connection.
engine = (
    create_engine(TEST_DATABASE_URL, connect_args={"check_same_thread": False}, poolclass=StaticPool)
    if _IS_SQLITE
    # Postgres needs neither: it is a real server, so every connection sees
    # the same schema, and StaticPool's single shared connection would stop
    # the suite from ever exercising two sessions at once.
    else create_engine(TEST_DATABASE_URL, future=True)
)
TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


@pytest.fixture(scope="session", autouse=True)
def _create_schema():
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    """slowapi's Limiter keys by client IP (get_remote_address), and every
    TestClient request reports the same address ("testclient") -- so
    without this, rate-limited endpoints like /api/auth/login (5/minute)
    accumulate a single shared counter across the ENTIRE test session
    instead of per-test, and any test file that adds a few more login calls
    than before can push earlier-passing tests over the limit and fail them
    with an unrelated 429. Resetting before each test gives every test the
    full limit budget, matching what "isolated test" should mean.
    """
    limiter.reset()
    yield


@pytest.fixture()
def db_session():
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(db_session):
    def _override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
