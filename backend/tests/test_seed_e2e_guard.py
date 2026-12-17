"""Phase 6 Batch 2E (P6-D4): the browser smoke tests' seed script adds people
with known passwords, so it must refuse anything but a local, empty, test
database. These pin its refusals; CI's e2e job proves the seeding itself."""
import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("seed_e2e", Path(__file__).resolve().parents[1] / "scripts" / "seed_e2e.py")
seed_e2e = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(seed_e2e)


@pytest.fixture
def local_env(monkeypatch, tmp_path):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/krama_e2e")
    monkeypatch.setenv("E2E_ACCOUNTS_FILE", str(tmp_path / "accounts.json"))


def test_a_local_development_database_is_allowed(local_env):
    assert seed_e2e.refusal() is None


@pytest.mark.parametrize("environment", [None, "production", "Production"])
def test_it_refuses_unless_told_this_is_development(local_env, monkeypatch, environment):
    if environment is None:
        monkeypatch.delenv("ENVIRONMENT")
    else:
        monkeypatch.setenv("ENVIRONMENT", environment)
    assert "not development" in seed_e2e.refusal()


@pytest.mark.parametrize("url", [
    "postgresql://user:pw@dpg-example-a.singapore-postgres.render.com/krama",
    "postgresql+psycopg2://user:pw@10.0.0.5:5432/krama",
    "postgresql://user:pw@localhost.example.com/krama",
])
def test_it_refuses_a_database_on_another_machine(local_env, monkeypatch, url):
    monkeypatch.setenv("DATABASE_URL", url)
    assert "not this machine" in seed_e2e.refusal()


def test_it_refuses_without_somewhere_to_write_the_accounts(local_env, monkeypatch):
    monkeypatch.delenv("E2E_ACCOUNTS_FILE")
    assert "E2E_ACCOUNTS_FILE" in seed_e2e.refusal()


def test_it_refuses_a_database_that_already_has_a_school(local_env, monkeypatch, db_session):
    from app.models import User
    from tests.conftest import TestingSessionLocal
    from tests.test_learning import _make_school

    _make_school(db_session, "seed-guard")
    db_session.commit()
    # Its own session on the test database, which main() closes itself.
    monkeypatch.setattr("app.database.SessionLocal", TestingSessionLocal)
    before = db_session.query(User).count()
    assert seed_e2e.main() == 1
    assert db_session.query(User).count() == before
