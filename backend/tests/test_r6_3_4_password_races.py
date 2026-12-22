"""R6-3 and R6-4 (Phase 6 re-audit, 22 Dec 2026): a password that changes
while it is being checked, and connections held while a check waits.

R6-3. A sign-in checks the password it was given against the hash the
account had when it began. If the owner changed the password meanwhile, the
sign-in used to answer 200, write "Signed In" to the activity log and leave
a device in Signed-In Devices, for a session refused at its first request.
Now it is what it is: details that no longer match. Nothing is counted
against the account, since the password was right when it was typed.

R6-4. Three admin actions on the Security page check the account password.
They held a database connection while they waited their turn at the check
(up to a minute behind a class signing in), and would have gone on with a
password that changed meanwhile.
"""
import json
import os
import threading

import pyotp
import pytest
from fastapi.testclient import TestClient

from app import dependencies
from app.api import routes_auth
from app.core.security import hash_first_password, hash_password
from app.core.totp import generate_backup_codes
from app.main import app
from app.models import AuditLog, User, UserSession
from app.services import auth_service
from tests.conftest import TestingSessionLocal
from tests.test_p6b2_sign_in_load import (
    _AS,
    PASSWORD,
    _assert_nothing_held,
    _change,
    _sign_in,
    _spy_bcrypt,
    _user,
)
from tests.test_p6b2_two_factor_races import own_sessions  # noqa: F401 -- a fixture
from tests.test_totp_replay_a014_a015 import _Clock, _code

ON_POSTGRES = os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql")
NO_MATCH = "Those sign-in details don't match. Please check them and try again."


@pytest.fixture
def clock(monkeypatch):
    return _Clock(monkeypatch)


def _change_elsewhere(user_id: str, new_hash: str) -> None:
    """The owner, or an admin's reset, on another connection."""
    elsewhere = TestingSessionLocal()
    try:
        elsewhere.get(User, user_id).password_hash = new_hash
        elsewhere.commit()
    finally:
        elsewhere.close()


def _changes_after(monkeypatch, module, name, user_id, new_hash):
    """Wrap module.name so that the password changes just after its first
    True (or non-empty) answer."""
    real = getattr(module, name)
    done = []

    def then_changed(*args, **kwargs):
        result = real(*args, **kwargs)
        if result and not done:
            done.append(True)
            _change_elsewhere(user_id, new_hash)
        return result

    monkeypatch.setattr(module, name, then_changed)
    return done


# --- R6-3: signing in -------------------------------------------------------


@pytest.mark.parametrize("role", ["STUDENT", "TEACHER"])
def test_a_sign_in_whose_password_changed_meanwhile_is_not_a_sign_in(client, db_session, monkeypatch, role):
    db = db_session
    user = _user(db, role)
    user.failed_login_attempts = 2
    db.commit()
    done = _changes_after(
        monkeypatch, auth_service, "verify_sign_in_password", user.id, hash_first_password("Reset-By-Admin-7")
    )
    late = _sign_in(client, user.email, PASSWORD, role)
    assert done
    assert late.status_code == 401, late.text
    detail = late.json()["detail"]
    assert (detail["code"], detail["message"]) == ("INVALID_CREDENTIALS", NO_MATCH)
    assert not [name for name in client.cookies if name.endswith("_sess")]

    db.expire_all()
    assert db.query(UserSession).filter(UserSession.user_id == user.id).count() == 0
    events = [e for (e,) in db.query(AuditLog.event_type).filter(AuditLog.user_id == user.id)]
    assert "auth.login.success" not in events
    # Neither counted against the account nor cleared.
    assert db.get(User, user.id).failed_login_attempts == 2


def test_an_admins_password_step_whose_password_changed_meanwhile_gives_no_challenge(client, db_session, monkeypatch):
    user = _user(db_session, "ADMIN", totp_secret=pyotp.random_base32())
    _changes_after(monkeypatch, auth_service, "verify_sign_in_password", user.id, hash_password("Reset-By-Krama-7"))
    late = _sign_in(client, user.email, PASSWORD, "ADMIN")
    assert late.status_code == 401 and "challengeToken" not in late.json()
    assert late.json()["detail"]["code"] == "INVALID_CREDENTIALS"


@pytest.mark.parametrize("with_code", ["authenticator", "backup"])
def test_a_second_step_whose_password_changed_meanwhile_is_not_a_sign_in(
    client, db_session, monkeypatch, clock, with_code
):
    """The same at the second step: checking backup codes takes long enough
    (about 17 s on production) for a reset to land in the middle."""
    db = db_session
    secret = pyotp.random_base32()
    codes = generate_backup_codes(2)
    user = _user(db, "ADMIN", totp_secret=secret)
    user.totp_backup_codes_json = json.dumps([hash_password(code) for code in codes])
    db.commit()
    clock.at(clock.base)
    challenge = _sign_in(client, user.email, PASSWORD, "ADMIN").json()["challengeToken"]
    name = "matched_totp_step" if with_code == "authenticator" else "matching_backup_code"
    done = _changes_after(monkeypatch, routes_auth, name, user.id, hash_password("Reset-By-Krama-7"))
    late = client.post(
        "/api/auth/2fa/verify-login",
        json={"challengeToken": challenge, "code": _code(secret, clock.base) if with_code == "authenticator" else codes[1]},
    )
    assert done
    assert late.status_code == 401, late.text
    assert late.json()["detail"]["message"] == "This verification step has expired. Please sign in again."
    db.expire_all()
    assert db.query(UserSession).filter(UserSession.user_id == user.id).count() == 0
    # The code was not spent on a sign-in that did not happen.
    stored = db.get(User, user.id)
    assert len(json.loads(stored.totp_backup_codes_json)) == 2 and stored.totp_last_used_step is None


@pytest.mark.skipif(not ON_POSTGRES, reason="a race needs a real database")
@pytest.mark.parametrize("round_", range(20))
def test_a_sign_in_and_a_password_change_at_once_leave_only_devices_that_work(
    client, db_session, own_sessions, round_  # noqa: F811
):
    """Both really at once. Whichever is written first, every device listed
    afterwards is one that still works: a sign-in written first is signed
    out by the change, and one written second is refused."""
    user = _user(db_session, "STUDENT")
    user_id, email = user.id, user.email
    results = {}
    with TestClient(app) as owner, TestClient(app) as other:
        assert _sign_in(owner, email, PASSWORD, "STUDENT").status_code == 200
        start = threading.Barrier(2)

        def change():
            start.wait()
            results["change"] = _change(owner, "STUDENT", PASSWORD, "Amber-Meadow-7315")

        def sign_in():
            start.wait()
            results["late"] = _sign_in(other, email, PASSWORD, "STUDENT")

        threads = [threading.Thread(target=change), threading.Thread(target=sign_in)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        assert results["change"].status_code == 200, results["change"].text
        assert results["late"].status_code in (200, 401), results["late"].text
        dependencies.active_sessions_cache.clear()
        listed = owner.get("/api/auth/sessions", headers=_AS["STUDENT"]).json()["sessions"]
        assert len(listed) == 1 and listed[0]["isCurrent"] is True
    db_session.expire_all()
    live = db_session.query(UserSession).filter(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
    assert live.count() == 1


# --- R6-4: the Security page ------------------------------------------------

ACTIONS = ["/api/auth/2fa/backup-codes/regenerate", "/api/auth/2fa/move/start"]


def _signed_in_admin(client, db, clock):
    secret = pyotp.random_base32()
    user = _user(db, "ADMIN", totp_secret=secret)
    user.totp_backup_codes_json = json.dumps([hash_password(code) for code in generate_backup_codes(2)])
    db.commit()
    clock.at(clock.base)
    challenge = _sign_in(client, user.email, PASSWORD, "ADMIN").json()["challengeToken"]
    signed = client.post(
        "/api/auth/2fa/verify-login", json={"challengeToken": challenge, "code": _code(secret, clock.base)}
    )
    assert signed.status_code == 200, signed.text
    clock.at(clock.base + 2)  # a code is good once: the next one
    return user, secret


def _act(client, path, password, code):
    return client.post(
        path,
        json={"password": password, "code": code},
        headers={"x-csrf-token": client.cookies.get("se_csrf"), **_AS["ADMIN"]},
    )


@pytest.mark.parametrize("path", ACTIONS)
def test_a_security_action_holds_no_connection_while_the_password_is_checked(
    client, db_session, monkeypatch, clock, path
):
    _user_, secret = _signed_in_admin(client, db_session, clock)
    seen = _spy_bcrypt(monkeypatch, db_session)
    done = _act(client, path, PASSWORD, _code(secret, clock.base + 2))
    assert done.status_code == 200, done.text
    _assert_nothing_held(seen)


@pytest.mark.parametrize("path", ACTIONS)
def test_a_wrong_password_there_is_still_just_wrong(client, db_session, clock, path):
    user, secret = _signed_in_admin(client, db_session, clock)
    before = user.totp_backup_codes_json
    refused = _act(client, path, "Not-The-Password-1", _code(secret, clock.base + 2))
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == "INVALID_PASSWORD"
    db_session.expire_all()
    assert db_session.get(User, user.id).totp_backup_codes_json == before


@pytest.mark.parametrize("path", ACTIONS)
def test_a_security_action_whose_password_changed_meanwhile_does_nothing(
    client, db_session, monkeypatch, clock, path
):
    db = db_session
    user, secret = _signed_in_admin(client, db, clock)
    codes, step = user.totp_backup_codes_json, user.totp_last_used_step
    done = _changes_after(monkeypatch, routes_auth, "verify_password", user.id, hash_password("Reset-By-Krama-7"))
    refused = _act(client, path, PASSWORD, _code(secret, clock.base + 2))
    assert done
    assert refused.status_code == 409, refused.text
    detail = refused.json()["detail"]
    assert detail["code"] == "PASSWORD_CHANGED_MEANWHILE"
    assert detail["message"].startswith("Your password was changed somewhere else while this was being done, so nothing was changed here.")
    db.expire_all()
    stored = db.get(User, user.id)
    assert stored.totp_backup_codes_json == codes
    assert stored.totp_pending_secret is None
    assert stored.totp_last_used_step == step  # the code was not spent


def test_every_password_check_a_person_waits_for_gives_the_connection_back_first():
    """A new caller of the password check has to be added here on purpose,
    after its connection is handed back first (as own_password_checked
    does)."""
    import pathlib
    import re

    root = pathlib.Path(routes_auth.__file__).resolve().parents[1]
    calls = {}
    for path in sorted(root.rglob("*.py")):
        if path.name == "security.py":
            continue
        found = re.findall(r"^(?!\s*#).*\b(verify_password|verify_sign_in_password|hash_password)\(", path.read_text(encoding="utf-8"), re.M)
        if found:
            calls[path.name] = sorted(found)
    assert calls == {
        "auth_service.py": ["verify_sign_in_password"],
        "routes_auth.py": ["hash_password", "verify_password", "verify_password"],
    }
