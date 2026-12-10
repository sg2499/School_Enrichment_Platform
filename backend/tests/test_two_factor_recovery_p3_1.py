"""Phase 4 Batch 6 (10 Dec 2026): two-factor recovery (NEW-P3-1, P4-D15).

Two-factor is mandatory for admins and can't be turned off, and setting it
up again while it is on is refused (A-015). Until this batch:
  * an admin with a new phone and a backup code could sign in but could
    never move the authenticator entry over;
  * an admin with neither was out for good;
  * Regenerate Backup Codes needed only the password.

Now:
  * Move To A New Phone (/2fa/move/start, /2fa/move/confirm): password and
    the current second factor, then a code from the new phone. New backup
    codes; every other device signed out.
  * Reset Two-Factor (/roster/people/{id}/reset-two-factor): a Super Admin,
    for a School Admin, after proving their OWN second factor. It also issues
    a temporary password, so the admin's next sign-in is a new admin's.
  * scripts/reset_two_factor.py for a Super Admin's own account.
  * Regenerate Backup Codes needs a code too.
  * Wrong codes on all of these count toward the account's lock.

Every test pins the clock to an exact 30-second step (the A-014 suite's
freezer), so which code is accepted is never left to the wall clock.
"""
import datetime as dt
import importlib
import json
import time
import types

import jwt
import pyotp
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.api import routes_auth
from app.core import totp as totp_module
from app.core.config import ALGORITHM, SECRET_KEY
from app.core.security import hash_password
from app.main import app
from app.models import AuditLog, School, SchoolAdmin, Teacher, User, UserSession

PASSWORD = "Passw0rd1"
NEW_PASSWORD = "Fresh-Passw0rd-42"
CODE_MISSING = "Enter the 6-digit code from your authenticator app, or one of your backup codes."
CODE_WRONG = "That code didn't match. Check your authenticator app, or enter one of your backup codes."
MOVE_EXPIRED = "This move has run out of time or was started again elsewhere. Choose Move To A New Phone to start again."


# --- helpers -------------------------------------------------------------------


class _Clock:
    def __init__(self, monkeypatch):
        self._mp = monkeypatch
        self.base = int(time.time() // 30)

    def at(self, step: int) -> None:
        Frozen = step * 30 + 5

        class _FrozenDateTime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(Frozen, tz)

        self._mp.setattr(totp_module, "_now", lambda: float(Frozen), raising=False)
        self._mp.setattr(routes_auth, "datetime", _FrozenDateTime)
        self._mp.setattr(pyotp.totp, "datetime", types.SimpleNamespace(datetime=_FrozenDateTime))


@pytest.fixture
def clock(monkeypatch):
    return _Clock(monkeypatch)


def _code(secret: str, step: int) -> str:
    return pyotp.TOTP(secret).generate_otp(step)


_SCHOOL_COUNT = [0]


def _make_user(db, email: str, role: str) -> User:
    user = User(full_name=f"{role.title()} {email.split('@')[0]}", email=email, password_hash=hash_password(PASSWORD), role=role)
    db.add(user)
    db.flush()
    if role == "ADMIN":
        _SCHOOL_COUNT[0] += 1
        school = School(name=f"Recovery School {_SCHOOL_COUNT[0]}", board="CBSE", city="Pune")
        db.add(school)
        db.flush()
        db.add(SchoolAdmin(user_id=user.id, school_id=school.id))
    db.commit()
    db.refresh(user)
    return user


def _password_login(client, email: str, password: str = PASSWORD):
    client.cookies.clear()
    return client.post("/api/auth/login", json={"identifier": email, "password": password})


def _csrf(client) -> dict:
    return {"x-csrf-token": client.cookies.get("se_csrf")}


def _enrol(client, db, clock, email: str, step: int, role: str = "ADMIN") -> tuple[User, str, list[str]]:
    """A signed-out admin with two-factor on, enabled with the code for `step`."""
    user = _make_user(db, email, role)
    assert _password_login(client, email).status_code == 200
    headers = _csrf(client)
    secret = client.post("/api/auth/2fa/setup", headers=headers).json()["secret"]
    clock.at(step)
    enabled = client.post("/api/auth/2fa/enable", json={"code": _code(secret, step)}, headers=headers)
    assert enabled.status_code == 200, enabled.text
    client.post("/api/auth/logout", headers=headers)
    client.cookies.clear()
    return user, secret, enabled.json()["backupCodes"]


def _sign_in(client, email: str, code: str, password: str = PASSWORD):
    challenge = _password_login(client, email, password).json()
    assert challenge.get("twoFactorRequired") is True, challenge
    return client.post("/api/auth/2fa/verify-login", json={"challengeToken": challenge["challengeToken"], "code": code})


def _signed_in(client, email: str, code: str) -> dict:
    response = _sign_in(client, email, code)
    assert response.status_code == 200, response.text
    return _csrf(client)


def _events(db, user_id: str, event_type: str) -> int:
    db.expire_all()
    return db.query(AuditLog).filter(AuditLog.user_id == user_id, AuditLog.event_type == event_type).count()


def _fresh(db, user_id: str) -> User:
    db.expire_all()
    return db.get(User, user_id)


def _refused(response, status: int, code: str, message: str | None = None) -> None:
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code
    if message is not None:
        assert response.json()["detail"]["message"] == message


# --- Move To A New Phone ---------------------------------------------------------------------


def test_move_with_a_current_code_moves_the_phone_and_signs_out_other_devices(client, db_session, clock):
    S = clock.base
    user, old_secret, old_backups = _enrol(client, db_session, clock, "move-code@example.com", S - 10)

    other = TestClient(app)
    clock.at(S - 8)
    other_headers = _signed_in(other, user.email, _code(old_secret, S - 8))
    clock.at(S - 6)
    headers = _signed_in(client, user.email, _code(old_secret, S - 6))

    clock.at(S - 4)
    started = client.post(
        "/api/auth/2fa/move/start", json={"password": PASSWORD, "code": _code(old_secret, S - 4)}, headers=headers
    )
    assert started.status_code == 200, started.text
    body = started.json()
    new_secret = body["secret"]
    assert new_secret != old_secret and body["qrCodeDataUrl"].startswith("data:image/png;base64,")
    assert body["backupCodesLeft"] == 10
    # Nothing has moved yet: the old phone still signs in elsewhere.
    assert _fresh(db_session, user.id).totp_secret == old_secret

    confirmed = client.post(
        "/api/auth/2fa/move/confirm", json={"moveToken": body["moveToken"], "code": _code(new_secret, S - 4)}, headers=headers
    )
    assert confirmed.status_code == 200, confirmed.text
    new_backups = confirmed.json()["backupCodes"]
    assert len(new_backups) == 10 and not set(new_backups) & set(old_backups)
    assert confirmed.json()["otherDevicesSignedOut"] == 1

    stored = _fresh(db_session, user.id)
    assert stored.totp_secret == new_secret and stored.totp_pending_secret is None and stored.totp_enabled
    assert stored.totp_last_used_step == S - 4

    # This device stays signed in; the other one is out.
    assert client.get("/api/auth/me").status_code == 200
    assert other.get("/api/auth/me", headers=other_headers).status_code == 401
    other.close()

    clock.at(S - 2)
    # The old phone and the old backup codes no longer sign in...
    assert _sign_in(TestClient(app), user.email, _code(old_secret, S - 2)).status_code == 401
    assert _sign_in(TestClient(app), user.email, old_backups[0]).status_code == 401
    # ...the new phone and a new backup code do.
    assert _sign_in(TestClient(app), user.email, _code(new_secret, S - 2)).status_code == 200
    assert _sign_in(TestClient(app), user.email, new_backups[0]).status_code == 200
    # The code that confirmed the new phone was spent (A-014).
    clock.at(S - 4)
    assert _sign_in(TestClient(app), user.email, _code(new_secret, S - 4)).status_code == 401

    assert _events(db_session, user.id, "auth.2fa.move_started") == 1
    assert _events(db_session, user.id, "auth.2fa.moved") == 1


def test_move_with_a_backup_code_spends_that_code(client, db_session, clock):
    """The new-phone case: the old phone is gone, a backup code signs in and
    another one starts the move."""
    S = clock.base
    user, old_secret, backups = _enrol(client, db_session, clock, "move-backup@example.com", S - 10)
    clock.at(S - 6)
    headers = _signed_in(client, user.email, backups[0])

    started = client.post("/api/auth/2fa/move/start", json={"password": PASSWORD, "code": backups[1]}, headers=headers)
    assert started.status_code == 200, started.text
    assert started.json()["backupCodesLeft"] == 8
    assert len(json.loads(_fresh(db_session, user.id).totp_backup_codes_json)) == 8
    # Spent: it can't start a second move, nor sign in.
    again = client.post("/api/auth/2fa/move/start", json={"password": PASSWORD, "code": backups[1]}, headers=headers)
    _refused(again, 400, "INVALID_CODE", CODE_WRONG)

    new_secret = _fresh(db_session, user.id).totp_pending_secret
    assert new_secret
    events = db_session.query(AuditLog).filter(AuditLog.user_id == user.id, AuditLog.event_type == "auth.2fa.move_started").all()
    assert json.loads(events[0].event_data_json)["provedWith"] == "backup code"


def test_move_refuses_a_wrong_password_a_wrong_code_and_a_used_code_and_changes_nothing(client, db_session, clock):
    S = clock.base
    user, secret, _ = _enrol(client, db_session, clock, "move-wrong@example.com", S - 10)
    clock.at(S - 6)
    headers = _signed_in(client, user.email, _code(secret, S - 6))

    wrong_password = client.post(
        "/api/auth/2fa/move/start", json={"password": "not-it-1A", "code": _code(secret, S - 5)}, headers=headers
    )
    _refused(wrong_password, 400, "INVALID_PASSWORD")
    # The code was not looked at, so it was not spent.
    assert _fresh(db_session, user.id).totp_last_used_step == S - 6

    missing = client.post("/api/auth/2fa/move/start", json={"password": PASSWORD}, headers=headers)
    _refused(missing, 400, "VALIDATION_ERROR", CODE_MISSING)

    wrong_code = client.post("/api/auth/2fa/move/start", json={"password": PASSWORD, "code": "000000"}, headers=headers)
    _refused(wrong_code, 400, "INVALID_CODE", CODE_WRONG)
    assert _fresh(db_session, user.id).failed_login_attempts == 1

    used = client.post(
        "/api/auth/2fa/move/start", json={"password": PASSWORD, "code": _code(secret, S - 6)}, headers=headers
    )
    _refused(used, 400, "CODE_ALREADY_USED")
    # A real code typed twice is not a guess.
    stored = _fresh(db_session, user.id)
    assert stored.failed_login_attempts == 1
    assert stored.totp_pending_secret is None and stored.totp_secret == secret
    # Still signed in: none of these is a 401.
    assert client.get("/api/auth/me").status_code == 200


def test_five_wrong_codes_lock_the_account_for_signing_in_too(client, db_session, clock):
    S = clock.base
    user, secret, _ = _enrol(client, db_session, clock, "move-cap@example.com", S - 10)
    clock.at(S - 6)
    headers = _signed_in(client, user.email, _code(secret, S - 6))

    for attempt in range(4):
        response = client.post("/api/auth/2fa/move/start", json={"password": PASSWORD, "code": f"11111{attempt}"}, headers=headers)
        _refused(response, 400, "INVALID_CODE")
    fifth = client.post("/api/auth/2fa/move/start", json={"password": PASSWORD, "code": "222222"}, headers=headers)
    _refused(fifth, 423, "ACCOUNT_LOCKED")
    assert "Too many incorrect codes" in fifth.json()["detail"]["message"]
    assert "platform administrator" in fifth.json()["detail"]["message"]

    # Locked: even the right code is refused here, and at sign-in.
    right = client.post(
        "/api/auth/2fa/move/start", json={"password": PASSWORD, "code": _code(secret, S - 5)}, headers=headers
    )
    _refused(right, 423, "ACCOUNT_LOCKED")
    # Already locked: the sentence does not guess the cause (wrong passwords
    # from many networks set the same lock).
    assert "more after too many incorrect sign-in attempts or codes" in right.json()["detail"]["message"]
    # The sign-in page is refused at the password step already.
    assert _password_login(TestClient(app), user.email).status_code == 423
    assert _fresh(db_session, user.id).totp_pending_secret is None
    # Regenerate is capped by the same lock.
    regen = client.post(
        "/api/auth/2fa/backup-codes/regenerate", json={"password": PASSWORD, "code": _code(secret, S - 5)}, headers=headers
    )
    _refused(regen, 423, "ACCOUNT_LOCKED")


def test_confirm_refuses_a_ticket_that_does_not_match(client, db_session, clock):
    S = clock.base
    user, secret, _ = _enrol(client, db_session, clock, "move-ticket@example.com", S - 10)
    stranger, stranger_secret, _ = _enrol(client, db_session, clock, "move-stranger@example.com", S - 10)
    other = TestClient(app)
    clock.at(S - 8)
    other_headers = _signed_in(other, user.email, _code(secret, S - 8))
    clock.at(S - 6)
    headers = _signed_in(client, user.email, _code(secret, S - 6))

    clock.at(S - 5)
    first = client.post("/api/auth/2fa/move/start", json={"password": PASSWORD, "code": _code(secret, S - 5)}, headers=headers).json()
    clock.at(S - 4)
    second = client.post("/api/auth/2fa/move/start", json={"password": PASSWORD, "code": _code(secret, S - 4)}, headers=headers).json()
    new_code = _code(second["secret"], S - 4)

    # A ticket from an earlier start: its secret was replaced.
    _refused(client.post("/api/auth/2fa/move/confirm", json={"moveToken": first["moveToken"], "code": _code(first["secret"], S - 4)}, headers=headers), 409, "MOVE_EXPIRED", MOVE_EXPIRED)
    # The right ticket, from another device of the same account.
    _refused(other.post("/api/auth/2fa/move/confirm", json={"moveToken": second["moveToken"], "code": new_code}, headers=other_headers), 409, "MOVE_EXPIRED")
    other.close()
    # Someone else's ticket.
    forged = jwt.encode(
        {**jwt.decode(second["moveToken"], SECRET_KEY, algorithms=[ALGORITHM]), "sub": stranger.id}, SECRET_KEY, algorithm=ALGORITHM
    )
    _refused(client.post("/api/auth/2fa/move/confirm", json={"moveToken": forged, "code": new_code}, headers=headers), 409, "MOVE_EXPIRED")
    # Run out of time.
    expired = jwt.encode(
        {**jwt.decode(second["moveToken"], SECRET_KEY, algorithms=[ALGORITHM]), "exp": int(time.time()) - 60},
        SECRET_KEY,
        algorithm=ALGORITHM,
    )
    _refused(client.post("/api/auth/2fa/move/confirm", json={"moveToken": expired, "code": new_code}, headers=headers), 409, "MOVE_EXPIRED")
    # A ticket is not a way in.
    assert TestClient(app).get("/api/auth/me", headers={"Authorization": f"Bearer {second['moveToken']}"}).status_code == 401
    # A wrong code from the new phone: refused, counted, nothing moved.
    _refused(client.post("/api/auth/2fa/move/confirm", json={"moveToken": second["moveToken"], "code": "000000"}, headers=headers), 400, "INVALID_CODE")
    assert _fresh(db_session, user.id).totp_secret == secret

    # After a password change (this device kept), the ticket no longer counts.
    changed = client.post(
        "/api/auth/change-password",
        json={"currentPassword": PASSWORD, "newPassword": NEW_PASSWORD, "keepSignedIn": True},
        headers=headers,
    )
    assert changed.status_code == 200, changed.text
    _refused(client.post("/api/auth/2fa/move/confirm", json={"moveToken": second["moveToken"], "code": new_code}, headers=_csrf(client)), 409, "MOVE_EXPIRED")
    assert _fresh(db_session, user.id).totp_secret == secret


def test_plain_setup_during_a_move_is_still_refused_and_ends_the_move(client, db_session, clock):
    """A-015 guard: setup and enable while two-factor is on stay refused, and
    the pending secret they clear takes a half-done move with it."""
    S = clock.base
    user, secret, _ = _enrol(client, db_session, clock, "move-a015@example.com", S - 10)
    clock.at(S - 6)
    headers = _signed_in(client, user.email, _code(secret, S - 6))
    clock.at(S - 5)
    started = client.post("/api/auth/2fa/move/start", json={"password": PASSWORD, "code": _code(secret, S - 5)}, headers=headers).json()

    _refused(client.post("/api/auth/2fa/setup", headers=headers), 409, "TWO_FACTOR_ALREADY_ON")
    _refused(client.post("/api/auth/2fa/enable", json={"code": _code(started["secret"], S - 5)}, headers=headers), 409, "TWO_FACTOR_ALREADY_ON")
    assert _fresh(db_session, user.id).totp_pending_secret is None
    _refused(
        client.post("/api/auth/2fa/move/confirm", json={"moveToken": started["moveToken"], "code": _code(started["secret"], S - 5)}, headers=headers),
        409,
        "MOVE_EXPIRED",
    )
    assert _fresh(db_session, user.id).totp_secret == secret


def test_an_admin_without_two_factor_cannot_reach_the_move(client, db_session):
    user = _make_user(db_session, "move-none@example.com", "ADMIN")
    assert _password_login(client, user.email).status_code == 200
    response = client.post("/api/auth/2fa/move/start", json={"password": PASSWORD, "code": "123456"}, headers=_csrf(client))
    _refused(response, 403, "TWO_FACTOR_SETUP_REQUIRED")


def test_a_super_admin_can_move_their_own_phone(client, db_session, clock):
    S = clock.base
    user, secret, _ = _enrol(client, db_session, clock, "move-super@example.com", S - 10, role="SUPER_ADMIN")
    clock.at(S - 6)
    headers = _signed_in(client, user.email, _code(secret, S - 6))
    clock.at(S - 5)
    started = client.post("/api/auth/2fa/move/start", json={"password": PASSWORD, "code": _code(secret, S - 5)}, headers=headers)
    assert started.status_code == 200, started.text
    confirmed = client.post(
        "/api/auth/2fa/move/confirm",
        json={"moveToken": started.json()["moveToken"], "code": _code(started.json()["secret"], S - 5)},
        headers=headers,
    )
    assert confirmed.status_code == 200, confirmed.text


# --- Regenerate Backup Codes needs a code ----------------------------------------------------


def test_regenerating_backup_codes_needs_a_code_as_well_as_the_password(client, db_session, clock):
    S = clock.base
    user, secret, old_backups = _enrol(client, db_session, clock, "regen-code@example.com", S - 10)
    clock.at(S - 6)
    headers = _signed_in(client, user.email, _code(secret, S - 6))

    password_only = client.post("/api/auth/2fa/backup-codes/regenerate", json={"password": PASSWORD}, headers=headers)
    _refused(password_only, 400, "VALIDATION_ERROR", CODE_MISSING)
    wrong = client.post("/api/auth/2fa/backup-codes/regenerate", json={"password": PASSWORD, "code": "000000"}, headers=headers)
    _refused(wrong, 400, "INVALID_CODE", CODE_WRONG)
    assert json.loads(_fresh(db_session, user.id).totp_backup_codes_json) and _fresh(db_session, user.id).failed_login_attempts == 1

    clock.at(S - 5)
    ok = client.post(
        "/api/auth/2fa/backup-codes/regenerate", json={"password": PASSWORD, "code": _code(secret, S - 5)}, headers=headers
    )
    assert ok.status_code == 200, ok.text
    assert not set(ok.json()["backupCodes"]) & set(old_backups)
    # A correct code clears the count of wrong ones, as at sign-in.
    assert _fresh(db_session, user.id).failed_login_attempts == 0
    # A backup code also proves it (and is replaced with the rest).
    again = client.post(
        "/api/auth/2fa/backup-codes/regenerate", json={"password": PASSWORD, "code": ok.json()["backupCodes"][0]}, headers=headers
    )
    assert again.status_code == 200, again.text


# --- Reset Two-Factor, by a Super Admin, for a School Admin -----------------------------------


def _super_admin_signed_in(client, db, clock, email: str, S: int) -> tuple[User, str, dict]:
    sa, sa_secret, _ = _enrol(client, db, clock, email, S - 10, role="SUPER_ADMIN")
    clock.at(S - 6)
    return sa, sa_secret, _signed_in(client, email, _code(sa_secret, S - 6))


def test_a_super_admin_resets_a_school_admins_two_factor_with_their_own_code(client, db_session, clock):
    S = clock.base
    admin, admin_secret, _ = _enrol(client, db_session, clock, "reset-target@example.com", S - 10)
    admin_device = TestClient(app)
    clock.at(S - 8)
    admin_headers = _signed_in(admin_device, admin.email, _code(admin_secret, S - 8))
    sa, sa_secret, headers = _super_admin_signed_in(client, db_session, clock, "reset-super@example.com", S)

    listed = client.get("/api/roster/people", params={"role": "ADMIN"})
    assert listed.status_code == 200, listed.text
    assert next(p for p in listed.json()["people"] if p["id"] == admin.id)["twoFactor"] is True

    clock.at(S - 5)
    reset = client.post(f"/api/roster/people/{admin.id}/reset-two-factor", json={"code": _code(sa_secret, S - 5)}, headers=headers)
    assert reset.status_code == 200, reset.text
    assert reset.headers["cache-control"] == "no-store"
    body = reset.json()
    assert body["signInWith"] == admin.email and body["mustChangePassword"] is True and body["twoFactorReset"] is True
    temporary = body["temporaryPassword"]

    stored = _fresh(db_session, admin.id)
    assert not stored.totp_enabled and stored.totp_secret is None and stored.totp_backup_codes_json is None
    assert stored.totp_last_used_step is None and stored.must_change_password
    # The Super Admin's code was spent.
    assert _fresh(db_session, sa.id).totp_last_used_step == S - 5
    # The admin's open session is over.
    assert admin_device.get("/api/auth/me", headers=admin_headers).status_code == 401
    admin_device.close()
    assert _events(db_session, sa.id, "roster.person_two_factor_reset") == 1
    assert _events(db_session, admin.id, "auth.two_factor_reset_by_admin") == 1
    listed = client.get("/api/roster/people", params={"role": "ADMIN"}).json()["people"]
    assert next(p for p in listed if p["id"] == admin.id)["twoFactor"] is False

    # The old password no longer works; the next sign-in is a new admin's.
    fresh = TestClient(app)
    assert _password_login(fresh, admin.email).status_code == 401
    signed = _password_login(fresh, admin.email, temporary)
    assert signed.status_code == 200 and "twoFactorRequired" not in signed.json()
    fresh_headers = _csrf(fresh)
    _refused(fresh.get("/api/roster/people"), 403, "PASSWORD_CHANGE_REQUIRED")
    changed = fresh.post(
        "/api/auth/change-password", json={"currentPassword": temporary, "newPassword": NEW_PASSWORD, "keepSignedIn": True}, headers=fresh_headers
    )
    assert changed.status_code == 200, changed.text
    _refused(fresh.get("/api/roster/people"), 403, "TWO_FACTOR_SETUP_REQUIRED")
    assert fresh.post("/api/auth/2fa/setup", headers=_csrf(fresh)).status_code == 200
    fresh.close()


def test_a_reset_is_refused_without_the_super_admins_own_right_code(client, db_session, clock):
    S = clock.base
    admin, admin_secret, _ = _enrol(client, db_session, clock, "reset-nocode-target@example.com", S - 10)
    sa, sa_secret, headers = _super_admin_signed_in(client, db_session, clock, "reset-nocode-super@example.com", S)
    url = f"/api/roster/people/{admin.id}/reset-two-factor"

    _refused(client.post(url, json={}, headers=headers), 400, "VALIDATION_ERROR", CODE_MISSING)
    _refused(client.post(url, json={"code": "000000"}, headers=headers), 400, "INVALID_CODE", CODE_WRONG)
    assert _fresh(db_session, sa.id).failed_login_attempts == 1
    # The code the Super Admin signed in with is spent.
    _refused(client.post(url, json={"code": _code(sa_secret, S - 6)}, headers=headers), 400, "CODE_ALREADY_USED")
    # The admin's own code is not the Super Admin's.
    clock.at(S - 5)
    _refused(client.post(url, json={"code": _code(admin_secret, S - 5)}, headers=headers), 400, "INVALID_CODE")

    stored = _fresh(db_session, admin.id)
    assert stored.totp_enabled and stored.totp_secret == admin_secret and not stored.must_change_password
    assert _events(db_session, admin.id, "auth.two_factor_reset_by_admin") == 0


def test_who_and_what_a_reset_refuses(client, db_session, clock):
    S = clock.base
    admin, admin_secret, _ = _enrol(client, db_session, clock, "reset-who-admin@example.com", S - 10)
    colleague, _, _ = _enrol(client, db_session, clock, "reset-who-colleague@example.com", S - 10)
    other_super, _, _ = _enrol(client, db_session, clock, "reset-who-super2@example.com", S - 10, role="SUPER_ADMIN")
    no_two_factor = _make_user(db_session, "reset-who-fresh@example.com", "ADMIN")
    inactive, _, _ = _enrol(client, db_session, clock, "reset-who-inactive@example.com", S - 10)
    inactive_row = db_session.get(User, inactive.id)
    inactive_row.is_active = False
    teacher = _make_user(db_session, "reset-who-teacher@example.com", "TEACHER")
    db_session.add(Teacher(user_id=teacher.id, school_id=db_session.query(SchoolAdmin).filter_by(user_id=admin.id).one().school_id, teacher_code="RWT-0001"))
    db_session.commit()

    # A School Admin may not reset anyone, a colleague included.
    clock.at(S - 8)
    admin_headers = _signed_in(client, admin.email, _code(admin_secret, S - 8))
    _refused(
        client.post(f"/api/roster/people/{colleague.id}/reset-two-factor", json={"code": _code(admin_secret, S - 7)}, headers=admin_headers),
        403,
        "FORBIDDEN",
        "Only a Super Admin can reset an admin's two-factor.",
    )
    assert _fresh(db_session, admin.id).totp_last_used_step == S - 8

    sa, sa_secret, headers = _super_admin_signed_in(client, db_session, clock, "reset-who-super@example.com", S)
    clock.at(S - 5)
    code = _code(sa_secret, S - 5)
    _refused(client.post(f"/api/roster/people/{other_super.id}/reset-two-factor", json={"code": code}, headers=headers), 403, "FORBIDDEN")
    _refused(client.post(f"/api/roster/people/{sa.id}/reset-two-factor", json={"code": code}, headers=headers), 422, "VALIDATION_ERROR")
    _refused(client.post(f"/api/roster/people/{teacher.id}/reset-two-factor", json={"code": code}, headers=headers), 422, "VALIDATION_ERROR")
    _refused(client.post(f"/api/roster/people/{no_two_factor.id}/reset-two-factor", json={"code": code}, headers=headers), 409, "NOT_ENABLED")
    _refused(client.post(f"/api/roster/people/{inactive.id}/reset-two-factor", json={"code": code}, headers=headers), 409, "ACCOUNT_INACTIVE")
    _refused(client.post("/api/roster/people/no-such-person/reset-two-factor", json={"code": code}, headers=headers), 404, "NOT_FOUND")
    # None of those refusals spent the Super Admin's code.
    assert _fresh(db_session, sa.id).totp_last_used_step == S - 6
    assert client.post(f"/api/roster/people/{admin.id}/reset-two-factor", json={"code": code}, headers=headers).status_code == 200


# --- The script, for a Super Admin's own account --------------------------------------------


def _script(db, monkeypatch):
    from app import database

    class _Keep:
        def __call__(self):
            return self

        def __getattr__(self, name):
            return getattr(db, name)

        def close(self):
            pass

    monkeypatch.setattr(database, "SessionLocal", _Keep())
    return importlib.import_module("scripts.reset_two_factor")


def test_the_script_resets_a_super_admin_and_only_a_super_admin(client, db_session, clock, monkeypatch, capsys):
    S = clock.base
    sa, sa_secret, _ = _enrol(client, db_session, clock, "script-super@example.com", S - 10, role="SUPER_ADMIN")
    admin, admin_secret, _ = _enrol(client, db_session, clock, "script-admin@example.com", S - 10)
    clock.at(S - 6)
    device = TestClient(app)
    device_headers = _signed_in(device, sa.email, _code(sa_secret, S - 6))
    script = _script(db_session, monkeypatch)

    # Read-only by default.
    assert script.main(["--email", sa.email]) == 0
    assert "READ ONLY" in capsys.readouterr().out
    assert _fresh(db_session, sa.id).totp_enabled

    # A School Admin goes through the screen; a teacher has none.
    assert script.main(["--email", admin.email, "--by", sa.email, "--apply", "--yes"]) == 1
    assert "School Admin" in capsys.readouterr().out
    assert _fresh(db_session, admin.id).totp_enabled
    # --by must be an active Super Admin.
    assert script.main(["--email", sa.email, "--by", admin.email, "--apply", "--yes"]) == 1
    assert script.main(["--email", sa.email, "--apply", "--yes"]) == 1
    assert _fresh(db_session, sa.id).totp_enabled

    assert script.main(["--email", sa.email, "--by", sa.email, "--apply", "--yes"]) == 0
    assert "two-factor is off" in capsys.readouterr().out
    stored = _fresh(db_session, sa.id)
    assert not stored.totp_enabled and stored.totp_secret is None and stored.totp_backup_codes_json is None
    assert stored.totp_last_used_step is None
    assert device.get("/api/auth/me", headers=device_headers).status_code == 401
    device.close()
    assert _events(db_session, sa.id, "scripts.two_factor_reset") == 1
    assert _events(db_session, sa.id, "auth.two_factor_reset_by_operator") == 1

    # Same password; next sign-in asks for set-up.
    fresh = TestClient(app)
    signed = _password_login(fresh, sa.email)
    assert signed.status_code == 200 and "twoFactorRequired" not in signed.json()
    _refused(fresh.get("/api/roster/people", params={"role": "ADMIN"}), 403, "TWO_FACTOR_SETUP_REQUIRED")
    fresh.close()

    assert script.main(["--email", sa.email]) == 0
    assert "already off" in capsys.readouterr().out


def test_the_script_never_reads_a_secret(client, db_session, clock, monkeypatch, capsys):
    """He runs it without the TOTP encryption key in his shell: a secret
    stored under a key the script does not hold must not stop it."""
    sa = _make_user(db_session, "script-key@example.com", "SUPER_ADMIN")
    foreign = Fernet(Fernet.generate_key())
    sa._totp_secret_ciphertext = foreign.encrypt(b"JBSWY3DPEHPK3PXP").decode()
    sa._totp_pending_secret_ciphertext = foreign.encrypt(b"KRSXG5CTMVRXEZLU").decode()
    sa.totp_enabled = True
    sa.totp_backup_codes_json = json.dumps(["x"])
    db_session.commit()
    script = _script(db_session, monkeypatch)

    assert script.main(["--email", sa.email, "--by", sa.email, "--apply", "--yes"]) == 0
    db_session.expire_all()
    row = db_session.get(User, sa.id)
    assert row._totp_secret_ciphertext is None and row._totp_pending_secret_ciphertext is None and not row.totp_enabled


def test_the_script_prints_no_angle_brackets():
    from pathlib import Path

    text = Path(__file__).resolve().parents[1].joinpath("scripts", "reset_two_factor.py").read_text(encoding="utf-8")
    printed = [line for line in text.splitlines() if "print(" in line]
    assert printed and not any("<" in line for line in printed)


# --- Wording -----------------------------------------------------------------------------------


def test_the_turn_off_refusal_names_what_each_admin_can_do(client, db_session, clock):
    S = clock.base
    for email, role, expected in (
        ("words-admin@example.com", "ADMIN", "your platform administrator can reset two-factor"),
        ("words-super@example.com", "SUPER_ADMIN", "scripts/reset_two_factor.py"),
    ):
        user, secret, _ = _enrol(client, db_session, clock, email, S - 10, role=role)
        clock.at(S - 6)
        headers = _signed_in(client, email, _code(secret, S - 6))
        refused = client.post("/api/auth/2fa/disable", json={"password": PASSWORD}, headers=headers)
        _refused(refused, 400, "TWO_FACTOR_MANDATORY")
        message = refused.json()["detail"]["message"]
        assert "Move To A New Phone" in message and expected in message


# --- CSRF --------------------------------------------------------------------------------------


def test_the_new_actions_are_refused_without_the_csrf_token(client, db_session, clock):
    S = clock.base
    admin, admin_secret, _ = _enrol(client, db_session, clock, "csrf-admin@example.com", S - 10)
    sa, sa_secret, _headers = _super_admin_signed_in(client, db_session, clock, "csrf-super@example.com", S)
    clock.at(S - 5)
    reset = client.post(f"/api/roster/people/{admin.id}/reset-two-factor", json={"code": _code(sa_secret, S - 5)})
    _refused(reset, 403, "CSRF_VALIDATION_FAILED")
    move = client.post("/api/auth/2fa/move/start", json={"password": PASSWORD, "code": _code(sa_secret, S - 5)})
    _refused(move, 403, "CSRF_VALIDATION_FAILED")
    confirm = client.post("/api/auth/2fa/move/confirm", json={"moveToken": "x", "code": "123456"})
    _refused(confirm, 403, "CSRF_VALIDATION_FAILED")
    regen = client.post("/api/auth/2fa/backup-codes/regenerate", json={"password": PASSWORD, "code": _code(sa_secret, S - 5)})
    _refused(regen, 403, "CSRF_VALIDATION_FAILED")
    # Nothing was spent or changed.
    assert _fresh(db_session, sa.id).totp_last_used_step == S - 6
    assert _fresh(db_session, admin.id).totp_enabled
