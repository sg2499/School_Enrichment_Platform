"""Phase 3 Group 3 (2 Dec 2026): two-factor codes are single-use (A-014), and
two-factor setup can't be restarted while it is on (A-015).

A-014. A code is accepted for its own 30-second step and the step either
side (pyotp valid_window=1). The replay guard recorded the step of the
server's clock rather than the step the code belongs to, and the code that
turned two-factor on was never recorded. So:
  - a code typed early (phone a few seconds ahead) could be used again once
    its own step arrived;
  - a code could be used again in the next step;
  - an older code still in the window could be used after a newer one;
  - the enabling code could be used to sign in.
Now the step the code belongs to is recorded, at enable and at sign-in, and
any code from that step or an earlier one is refused with a sentence that
says what happened. A refused reuse is not counted as a wrong guess.

A-015. With two-factor on, /2fa/setup swapped in a new pending secret and
/2fa/enable could then replace the live secret and every backup code. Both
now answer 409 and change nothing, and a left-over pending secret is
cleared.

Every test pins the clock to an exact 30-second step. The freezer also pins
pyotp's own clock and the sign-in route's clock, which the code before this
change read; that is how the A-014 tests here were run against that code
and seen to fail there.
"""
import datetime as dt
import time
import types

import pyotp
import pytest

from app.api import routes_auth
from app.core import totp as totp_module
from app.core.security import hash_password
from app.models import AuditLog, School, SchoolAdmin, User

PASSWORD = "Passw0rd1"
CODE_USED = "That code has just been used. Wait for the next code in your authenticator app, then enter it."
ALREADY_ON = "Two-factor is already on for this account. Refresh this page to see its settings."


# --- helpers -------------------------------------------------------------------


class _Clock:
    """Pins every clock the two-factor checks read to `step`, 5 s in."""

    def __init__(self, monkeypatch):
        self._mp = monkeypatch
        self.base = int(time.time() // 30)  # near real time, so tokens and sessions are unaffected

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


def _make_admin(db, email: str) -> User:
    school = School(name="Two-Factor Replay School", board="CBSE", city="Pune")
    db.add(school)
    db.flush()
    user = User(full_name="Replay Admin", email=email, password_hash=hash_password(PASSWORD), role="ADMIN")
    db.add(user)
    db.flush()
    db.add(SchoolAdmin(user_id=user.id, school_id=school.id))
    db.commit()
    db.refresh(user)
    return user


def _password_login(client, email: str):
    client.cookies.clear()
    return client.post("/api/auth/login", json={"identifier": email, "password": PASSWORD})


def _csrf(client) -> dict:
    return {"x-csrf-token": client.cookies.get("se_csrf")}


def _enrol(client, db, clock, email: str, enable_step: int) -> tuple[User, str, list[str]]:
    """Sign in with a password, set up two-factor and enable it with the
    code for `enable_step` (clock pinned there). Signs out afterwards."""
    user = _make_admin(db, email)
    assert _password_login(client, email).status_code == 200
    headers = _csrf(client)
    secret = client.post("/api/auth/2fa/setup", headers=headers).json()["secret"]
    clock.at(enable_step)
    enabled = client.post("/api/auth/2fa/enable", json={"code": _code(secret, enable_step)}, headers=headers)
    assert enabled.status_code == 200, enabled.text
    client.post("/api/auth/logout", headers=headers)
    client.cookies.clear()
    return user, secret, enabled.json()["backupCodes"]


def _sign_in(client, email: str, code: str):
    """Password step, then the two-factor step with `code`."""
    challenge = _password_login(client, email).json()
    assert challenge["twoFactorRequired"] is True
    return client.post(
        "/api/auth/2fa/verify-login", json={"challengeToken": challenge["challengeToken"], "code": code}
    )


def _assert_reuse_refused(response) -> None:
    assert response.status_code == 401, response.text
    assert response.json()["detail"]["code"] == "INVALID_CODE"
    assert response.json()["detail"]["message"] == CODE_USED


def _events(db, user_id: str, event_type: str) -> int:
    db.expire_all()
    return db.query(AuditLog).filter(AuditLog.user_id == user_id, AuditLog.event_type == event_type).count()


# --- A-014: the cases the old guard let through -----------------------------------


def test_code_cannot_be_used_again_in_the_next_step(client, db_session, clock):
    S = clock.base
    _, secret, _ = _enrol(client, db_session, clock, "a014-next@example.com", S - 5)

    clock.at(S)
    assert _sign_in(client, "a014-next@example.com", _code(secret, S)).status_code == 200
    clock.at(S + 1)  # the code for S is still inside the window here
    _assert_reuse_refused(_sign_in(client, "a014-next@example.com", _code(secret, S)))


def test_code_typed_early_cannot_be_used_again_when_its_step_arrives(client, db_session, clock):
    """Phone a few seconds ahead: the code for S is typed while the server is
    still in S-1. It was filed under S-1, so at S it passed again."""
    S = clock.base
    _, secret, _ = _enrol(client, db_session, clock, "a014-early@example.com", S - 5)

    clock.at(S - 1)
    assert _sign_in(client, "a014-early@example.com", _code(secret, S)).status_code == 200
    clock.at(S)
    _assert_reuse_refused(_sign_in(client, "a014-early@example.com", _code(secret, S)))
    # ...and the older S-1 code, still in the window, is refused too.
    _assert_reuse_refused(_sign_in(client, "a014-early@example.com", _code(secret, S - 1)))


def test_code_for_the_next_step_cannot_be_used_again_at_that_step_or_after(client, db_session, clock):
    S = clock.base
    _, secret, _ = _enrol(client, db_session, clock, "a014-ahead@example.com", S - 5)

    clock.at(S)
    assert _sign_in(client, "a014-ahead@example.com", _code(secret, S + 1)).status_code == 200
    clock.at(S + 1)
    _assert_reuse_refused(_sign_in(client, "a014-ahead@example.com", _code(secret, S + 1)))
    clock.at(S + 2)
    _assert_reuse_refused(_sign_in(client, "a014-ahead@example.com", _code(secret, S + 1)))


def test_the_code_that_turned_two_factor_on_cannot_be_used_to_sign_in(client, db_session, clock):
    S = clock.base
    user, secret, _ = _enrol(client, db_session, clock, "a014-enable@example.com", S)

    clock.at(S)
    _assert_reuse_refused(_sign_in(client, "a014-enable@example.com", _code(secret, S)))
    clock.at(S + 1)
    _assert_reuse_refused(_sign_in(client, "a014-enable@example.com", _code(secret, S)))
    db_session.expire_all()
    assert db_session.get(User, user.id).totp_last_used_step == S


# --- A-014: what must keep working --------------------------------------------------


def test_same_code_twice_in_its_own_step_is_refused_with_audit_row(client, db_session, clock):
    S = clock.base
    user, secret, _ = _enrol(client, db_session, clock, "a014-same@example.com", S - 5)

    clock.at(S)
    assert _sign_in(client, "a014-same@example.com", _code(secret, S)).status_code == 200
    _assert_reuse_refused(_sign_in(client, "a014-same@example.com", _code(secret, S)))
    assert _events(db_session, user.id, "auth.login.2fa_replay_blocked") == 1


def test_the_next_steps_code_is_accepted_after_a_sign_in(client, db_session, clock):
    S = clock.base
    user, secret, _ = _enrol(client, db_session, clock, "a014-fresh@example.com", S)

    clock.at(S + 1)
    assert _sign_in(client, "a014-fresh@example.com", _code(secret, S + 1)).status_code == 200
    clock.at(S + 2)
    assert _sign_in(client, "a014-fresh@example.com", _code(secret, S + 2)).status_code == 200
    db_session.expire_all()
    assert db_session.get(User, user.id).totp_last_used_step == S + 2


def test_previous_steps_code_is_accepted_on_first_use(client, db_session, clock):
    """Clock drift the other way (phone behind) still works."""
    S = clock.base
    _, secret, _ = _enrol(client, db_session, clock, "a014-drift@example.com", S - 5)

    clock.at(S)
    assert _sign_in(client, "a014-drift@example.com", _code(secret, S - 1)).status_code == 200


def test_reuse_is_not_counted_toward_the_lockout_but_a_wrong_code_still_is(client, db_session, clock):
    S = clock.base
    user, secret, _ = _enrol(client, db_session, clock, "a014-lockout@example.com", S - 5)

    clock.at(S)
    assert _sign_in(client, "a014-lockout@example.com", _code(secret, S)).status_code == 200
    for _ in range(3):
        _assert_reuse_refused(_sign_in(client, "a014-lockout@example.com", _code(secret, S)))
    db_session.expire_all()
    assert not db_session.get(User, user.id).failed_login_attempts

    wrong = _sign_in(client, "a014-lockout@example.com", "000000" if _code(secret, S) != "000000" else "111111")
    assert wrong.status_code == 401
    assert wrong.json()["detail"]["message"] == "That code didn't match. Check your authenticator app and try again."
    db_session.expire_all()
    assert db_session.get(User, user.id).failed_login_attempts == 1


def test_backup_code_still_works_after_a_totp_sign_in_in_the_same_step(client, db_session, clock):
    S = clock.base
    _, secret, backup_codes = _enrol(client, db_session, clock, "a014-backup@example.com", S - 5)

    clock.at(S)
    assert _sign_in(client, "a014-backup@example.com", _code(secret, S)).status_code == 200
    assert _sign_in(client, "a014-backup@example.com", backup_codes[0]).status_code == 200


# --- matched_totp_step itself -------------------------------------------------------


def test_matched_step_accepts_exactly_what_pyotp_verify_accepts(monkeypatch):
    for _ in range(20):
        secret = pyotp.random_base32()
        now = 1_700_000_000 + int.from_bytes(__import__("os").urandom(3), "big")
        monkeypatch.setattr(totp_module, "_now", lambda now=now: float(now))
        step = now // 30
        for offset in range(-3, 4):
            code = pyotp.TOTP(secret).generate_otp(step + offset)
            expected = pyotp.TOTP(secret).verify(code, for_time=dt.datetime.fromtimestamp(now), valid_window=1)
            got = totp_module.matched_totp_step(secret, code)
            assert (got is not None) == expected
            if expected:
                # A code can match two steps only by coincidence; it must at least match its own.
                assert pyotp.TOTP(secret).generate_otp(got) == code
            assert totp_module.verify_totp_code(secret, code) == expected


def test_matched_step_against_rfc_6238_test_vectors(monkeypatch):
    """RFC 6238 Appendix B (SHA-1, 30 s steps), last six digits -- a check
    that does not come from pyotp itself."""
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # base32 of "12345678901234567890"
    for unix_time, eight_digits in [(59, "94287082"), (1111111109, "07081804"), (1234567890, "89005924")]:
        monkeypatch.setattr(totp_module, "_now", lambda t=unix_time: float(t))
        assert totp_module.matched_totp_step(secret, eight_digits[-6:]) == unix_time // 30


def test_matched_step_refuses_malformed_input(monkeypatch):
    secret = pyotp.random_base32()
    monkeypatch.setattr(totp_module, "_now", lambda: 1_700_000_005.0)
    good = pyotp.TOTP(secret).generate_otp(1_700_000_005 // 30)
    assert totp_module.matched_totp_step(secret, f"  {good} ") == 1_700_000_005 // 30  # surrounding spaces, as before
    for bad in ["", None, "abcdef", good + "0", good[:-1]]:
        assert totp_module.matched_totp_step(secret, bad) is None
    assert totp_module.matched_totp_step("", good) is None
    assert totp_module.matched_totp_step(None, good) is None
    assert totp_module.matched_totp_step("not-base32!!", good) is None


# --- A-015: no second setup while two-factor is on ----------------------------------


def _signed_in_with_two_factor(client, db, clock, email: str):
    S = clock.base
    user, secret, _ = _enrol(client, db, clock, email, S - 5)
    clock.at(S)
    assert _sign_in(client, email, _code(secret, S)).status_code == 200
    db.expire_all()
    before = db.get(User, user.id)
    return user, secret, before.totp_backup_codes_json


def test_setup_is_refused_while_two_factor_is_on(client, db_session, clock):
    user, secret, backup_json = _signed_in_with_two_factor(client, db_session, clock, "a015-setup@example.com")

    response = client.post("/api/auth/2fa/setup", headers=_csrf(client))
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "TWO_FACTOR_ALREADY_ON"
    assert response.json()["detail"]["message"] == ALREADY_ON
    assert set(response.json()) == {"detail"}  # no secret, no QR code

    db_session.expire_all()
    after = db_session.get(User, user.id)
    assert after.totp_enabled is True
    assert after.totp_secret == secret
    assert after.totp_pending_secret is None
    assert after.totp_backup_codes_json == backup_json
    assert _events(db_session, user.id, "auth.2fa.setup_refused_already_on") == 1
    assert _events(db_session, user.id, "auth.2fa.setup_started") == 1  # the first setup only
    # The Super Admin activity feed names the new event in words, not its code.
    from app.api.routes_overviews import _event_label

    assert _event_label("auth.2fa.setup_refused_already_on") == "Repeat Two-Factor Setup Refused"


def test_enable_is_refused_while_two_factor_is_on_and_a_left_over_pending_secret_is_cleared(
    client, db_session, clock
):
    user, secret, backup_json = _signed_in_with_two_factor(client, db_session, clock, "a015-enable@example.com")

    # A pending secret left from before this fix (setup used to allow it).
    leftover = pyotp.random_base32()
    row = db_session.get(User, user.id)
    row.totp_pending_secret = leftover
    db_session.commit()

    S = clock.base
    clock.at(S + 1)
    response = client.post(
        "/api/auth/2fa/enable", json={"code": _code(leftover, S + 1)}, headers=_csrf(client)
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "TWO_FACTOR_ALREADY_ON"
    assert response.json()["detail"]["message"] == ALREADY_ON
    assert "backupCodes" not in response.json()

    db_session.expire_all()
    after = db_session.get(User, user.id)
    assert after.totp_enabled is True
    assert after.totp_secret == secret
    assert after.totp_pending_secret is None
    assert after.totp_backup_codes_json == backup_json
    assert _events(db_session, user.id, "auth.2fa.enabled") == 1  # the first enable only


def test_first_time_setup_and_enable_still_work(client, db_session, clock):
    S = clock.base
    user = _make_admin(db_session, "a015-first@example.com")
    assert _password_login(client, user.email).status_code == 200
    headers = _csrf(client)
    first = client.post("/api/auth/2fa/setup", headers=headers)
    assert first.status_code == 200
    # Setting up again before enabling (e.g. a mis-scanned QR code) is still allowed.
    second = client.post("/api/auth/2fa/setup", headers=headers)
    assert second.status_code == 200
    secret = second.json()["secret"]
    clock.at(S)
    enabled = client.post("/api/auth/2fa/enable", json={"code": _code(secret, S)}, headers=headers)
    assert enabled.status_code == 200, enabled.text
    assert len(enabled.json()["backupCodes"]) == 10
