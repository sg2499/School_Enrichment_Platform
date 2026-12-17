"""Phase 6 Batch 2 (NEW-P6-1, NEW-P6-4): a class signing in together.

Measured on 16 Dec 2026 with the production start command held to 0.15 CPU
(claude/PHASE6_SPEC_16DEC.md, section 0.1): forty sign-ins at once held forty
database connections through forty bcrypt checks. The 31st child onward got
a generic 500 when the pool ran out, the worker was killed in one run, and
the health check took 46 s.

What these pin:
  * no sign-in or password change holds a database connection (an open
    transaction) while a password is checked;
  * full-cost password work runs one request at a time, through a gate a
    request passes once, and the gate is released on every way out;
  * a request that waits its whole turn is told it is busy, in its own
    words, never the generic text; so is one that finds the pool empty;
  * a password change that finds the password changed while it was checking
    writes nothing.

The timings themselves are not tested here: they are re-measured with the
load harness and recorded in the Batch 2 handover.
"""
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.api import routes_auth
from app.core import security
from app.core import errors as core_errors
from app.core.security import hash_first_password, hash_password
from app.core.totp import generate_backup_codes
from app.main import app
from app.models import School, SchoolAdmin, User
from app.services import auth_service, two_factor_service
from tests.conftest import TestingSessionLocal, engine

PASSWORD = "Quiet-Harbour-4821"
FIRST = "kX7mP2qR9tWz"
GENERIC = "Something went wrong on our side. Please try again in a moment."
_AS = {role: {"x-auth-role": role} for role in ("ADMIN", "SUPER_ADMIN", "TEACHER", "STUDENT")}
_COUNT = [0]


def _user(db, role: str, *, first: bool = False, totp_secret: str | None = None) -> User:
    _COUNT[0] += 1
    email = f"p6b2-{role.lower()}-{_COUNT[0]}-{time.time_ns()}@example.com"
    user = User(
        full_name=f"Load {role.title()}",
        email=email,
        password_hash=hash_first_password(FIRST) if first else hash_password(PASSWORD),
        role=role,
        must_change_password=first,
        totp_enabled=bool(totp_secret),
        totp_secret=totp_secret,
    )
    db.add(user)
    db.flush()
    if role == "ADMIN":
        school = School(name=f"Load School {_COUNT[0]}", board="CBSE", city="Pune")
        db.add(school)
        db.flush()
        db.add(SchoolAdmin(user_id=user.id, school_id=school.id))
    db.commit()
    db.refresh(user)
    return user


def _sign_in(client, identifier: str, password: str, sign_in_as: str | None = None):
    body = {"identifier": identifier, "password": password}
    if sign_in_as:
        body["signInAs"] = sign_in_as
    return client.post("/api/auth/login", json=body)


def _change(client, role: str, current: str, new: str):
    return client.post(
        "/api/auth/change-password",
        json={"currentPassword": current, "newPassword": new, "keepSignedIn": True},
        headers={"x-csrf-token": client.cookies.get("se_csrf"), **_AS[role]},
    )


class _HeldGate:
    """The password gate held by the test itself, with a short wait, so any
    request that needs it gives up almost at once."""

    def __init__(self, monkeypatch, wait: float = 0.3):
        monkeypatch.setattr(security, "PASSWORD_GATE_WAIT_SECONDS", wait, raising=False)

    def __enter__(self):
        # Before Batch 2 there is no gate: nothing is held, and the request
        # goes through -- which is what the tests below refuse.
        self.gate = getattr(security, "_password_gate", None)
        if self.gate is not None:
            assert self.gate.acquire(timeout=5), "the gate was not free"
        return self

    def __exit__(self, *exc):
        if self.gate is not None:
            self.gate.release()
        return False


def _gate_is_free() -> bool:
    if not hasattr(security, "_password_gate"):
        return True
    if security._password_gate.acquire(blocking=False):
        security._password_gate.release()
        return True
    return False


# --- no connection held while a password is checked -------------------------


def _spy_bcrypt(monkeypatch, db_session):
    """Records, at the first bcrypt computation of a request, whether the
    request's session had a transaction open and (on Postgres) how many
    connections were checked out of the pool."""
    from passlib.hash import bcrypt

    seen = []
    real = bcrypt._calc_checksum

    def checking(self, secret):
        if not seen:
            pooled = engine.pool.checkedout() if engine.dialect.name == "postgresql" else None
            seen.append((db_session.in_transaction(), pooled))
        return real(self, secret)

    monkeypatch.setattr(bcrypt, "_calc_checksum", checking)
    return seen


def _assert_nothing_held(seen):
    assert seen, "no password was checked"
    in_transaction, pooled = seen[0]
    assert in_transaction is False, "a transaction (and its connection) was held through the password check"
    if pooled is not None:
        assert pooled == 0, f"{pooled} connection(s) checked out during the password check"


@pytest.mark.parametrize("kind", ["full", "first", "wrong", "unknown"])
def test_a_sign_in_holds_no_connection_while_the_password_is_checked(client, db_session, monkeypatch, kind):
    """Fails on 6f9223d: the read that found the account left its
    transaction open through bcrypt, so each sign-in held a connection for
    its whole check (about 50 s each with thirty others)."""
    user = _user(db_session, "STUDENT", first=(kind == "first"))
    identifier = "nobody-p6b2@example.com" if kind == "unknown" else user.email
    password = {"full": PASSWORD, "first": FIRST, "wrong": "Not-The-Password-1", "unknown": PASSWORD}[kind]
    seen = _spy_bcrypt(monkeypatch, db_session)
    response = _sign_in(client, identifier, password, "STUDENT")
    assert response.status_code == (200 if kind in ("full", "first") else 401), response.text
    _assert_nothing_held(seen)


def test_a_password_change_holds_no_connection_while_it_checks_and_hashes(client, db_session, monkeypatch):
    """Fails on 6f9223d: the current password was checked and the new one
    hashed with the request's connection held throughout."""
    user = _user(db_session, "STUDENT", first=True)
    assert _sign_in(client, user.email, FIRST, "STUDENT").status_code == 200
    seen = _spy_bcrypt(monkeypatch, db_session)
    changed = _change(client, "STUDENT", FIRST, "Amber-Meadow-7315")
    assert changed.status_code == 200, changed.text
    _assert_nothing_held(seen)


# --- the gate ----------------------------------------------------------------


def _count_turns(monkeypatch):
    """Counts how many times requests take the gate (not re-entries)."""
    real = security._password_gate
    turns = [0]

    class Counting:
        def acquire(self, *args, **kwargs):
            got = real.acquire(*args, **kwargs)
            if got:
                turns[0] += 1
            return got

        def release(self):
            real.release()

    monkeypatch.setattr(security, "_password_gate", Counting())
    return turns


@pytest.mark.parametrize("kind", ["full", "first", "unknown"])
def test_every_kind_of_sign_in_waits_its_turn_exactly_once(client, db_session, monkeypatch, kind):
    """A7 under load: a sign-in against a first password runs two verifies
    (the cheap one and the full-cost dummy), and a code that matches no
    account runs one. All three must queue the same number of times, or the
    wait itself would tell an account that exists from one that doesn't."""
    user = _user(db_session, "STUDENT", first=(kind == "first"))
    identifier = "nobody-turns@example.com" if kind == "unknown" else user.email
    turns = _count_turns(monkeypatch)
    _sign_in(client, identifier, "Wrong-Password-99", "STUDENT")
    assert turns[0] == 1


def test_the_gate_is_reentrant_within_a_request():
    with security.password_gate():
        with security.password_gate():
            assert not _gate_is_free()
        assert not _gate_is_free()
    assert _gate_is_free()


@pytest.mark.parametrize("way", ["wrong", "unreadable", "error"])
def test_the_gate_is_free_again_after_every_way_out(client, db_session, monkeypatch, way):
    user = _user(db_session, "TEACHER")
    if way == "error":
        def broken(*args, **kwargs):
            raise RuntimeError("the hasher broke")

        monkeypatch.setattr(security.pwd_context, "verify", broken)
        with TestClient(app, raise_server_exceptions=False) as other:
            response = _sign_in(other, user.email, PASSWORD, "TEACHER")
        assert response.status_code == 500
    else:
        password = "Wrong-Password-99" if way == "wrong" else "has\x00a-nul"
        response = _sign_in(client, user.email, password, "TEACHER")
        assert response.status_code == 401, response.text
    assert _gate_is_free()


def test_a_waiter_cap_refuses_at_once_when_set(monkeypatch):
    """PASSWORD_GATE_MAX_WAITING is off unless Shailesh chooses it; when set,
    a request beyond it is refused without waiting."""
    monkeypatch.setattr(security, "PASSWORD_GATE_MAX_WAITING", 0)
    started = time.monotonic()
    with pytest.raises(security.PasswordWorkBusy):
        with security.password_gate():
            pass
    assert time.monotonic() - started < 0.5
    assert _gate_is_free()


def test_the_waiter_cap_leaves_threads_for_the_rest_of_the_school():
    """Every waiting request occupies one of the worker's threads. Measured
    at sixty at once without a cap, the health check and a teacher's page
    waited about 40 s for a thread, and dashboards ran the pool dry holding
    connections while they waited. The cap (plus the one request holding
    the gate) must leave a clear margin of threads for everything else."""
    import anyio
    import anyio.to_thread

    async def thread_count():
        return anyio.to_thread.current_default_thread_limiter().total_tokens

    threads = anyio.run(thread_count)
    cap = security.PASSWORD_GATE_MAX_WAITING
    assert cap is not None, "with no cap, waiting sign-ins can take every thread"
    assert cap + 1 <= threads - 5, (cap, threads)


def test_the_health_check_answers_while_the_gate_is_held(client, monkeypatch):
    with _HeldGate(monkeypatch, wait=30):
        started = time.monotonic()
        assert client.get("/api/health").status_code == 200
        assert time.monotonic() - started < 2


# --- busy, in the person's own words ------------------------------------------


@pytest.mark.parametrize("role,way_in", [("STUDENT", "STUDENT"), ("TEACHER", "TEACHER"), ("ADMIN", "ADMIN"), ("SUPER_ADMIN", "ADMIN")])
def test_a_sign_in_that_waited_its_whole_turn_is_told_it_is_busy(client, db_session, monkeypatch, role, way_in):
    """Fails on 6f9223d: there was no turn to wait for, and under load the
    request ended in the pool's 500 with the generic text."""
    user = _user(db_session, role)
    with _HeldGate(monkeypatch):
        response = _sign_in(client, user.email, PASSWORD, way_in)
    assert response.status_code == 503, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "SIGN_IN_BUSY"
    assert detail["message"] == core_errors.sign_in_busy_message(way_in)
    assert detail["message"] != GENERIC
    assert _gate_is_free()


def test_the_busy_sentences_are_true_for_whoever_reads_them():
    student = core_errors.sign_in_busy_message("STUDENT")
    assert student == (
        "Lots of people are signing in to Krama right now. Wait half a minute, then press Sign In again. "
        "If it keeps happening, tell your teacher."
    )
    assert core_errors.sign_in_busy_message("TEACHER").endswith("If it keeps happening, tell your school admin.")
    # The Admin way in is the Super Admin's too: nobody above them to tell.
    for way_in in ("ADMIN", None):
        assert core_errors.sign_in_busy_message(way_in) == (
            "Lots of people are signing in to Krama right now. Wait half a minute, then press Sign In again."
        )
    assert core_errors.password_change_busy_message("SUPER_ADMIN").endswith("then save it again.")
    assert core_errors.password_change_busy_message("ADMIN").endswith("tell your platform administrator.")
    # One server serves every school: the sentence never claims it is the
    # reader's own class or school that is busy.
    for role in ("STUDENT", "TEACHER", "ADMIN", "SUPER_ADMIN"):
        for message in (core_errors.sign_in_busy_message(role), core_errors.password_change_busy_message(role)):
            assert message.startswith("Lots of people are signing in to Krama right now")
            assert "your class" not in message


def test_busy_says_nothing_about_whether_the_account_exists(client, db_session, monkeypatch):
    user = _user(db_session, "STUDENT")
    with _HeldGate(monkeypatch):
        real = _sign_in(client, user.email, PASSWORD, "STUDENT").json()["detail"]
        nobody = _sign_in(client, "nobody-busy@example.com", PASSWORD, "STUDENT").json()["detail"]
    for detail in (real, nobody):
        detail.pop("requestId")
    assert real == nobody


def test_a_busy_sign_in_counts_nothing_against_the_account(client, db_session, monkeypatch):
    user = _user(db_session, "STUDENT")
    with _HeldGate(monkeypatch):
        for _ in range(6):
            assert _sign_in(client, user.email, "Wrong-Password-99", "STUDENT").status_code == 503
    db_session.refresh(user)
    assert not user.failed_login_attempts and user.locked_until is None
    assert _sign_in(client, user.email, PASSWORD, "STUDENT").status_code == 200


@pytest.mark.parametrize("role", ["STUDENT", "TEACHER"])
def test_a_password_change_that_waited_its_whole_turn_is_told_it_is_busy(client, db_session, monkeypatch, role):
    user = _user(db_session, role, first=True)
    assert _sign_in(client, user.email, FIRST, role).status_code == 200
    with _HeldGate(monkeypatch):
        response = _change(client, role, FIRST, "Amber-Meadow-7315")
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "SIGN_IN_BUSY"
    assert response.json()["detail"]["message"] == core_errors.password_change_busy_message(role)
    db_session.refresh(user)
    assert user.must_change_password is True, "nothing may be written"
    assert _change(client, role, FIRST, "Amber-Meadow-7315").status_code == 200


def test_an_empty_pool_is_busy_not_broken(db_session, monkeypatch):
    """NEW-P6-4. Fails on 6f9223d: the pool's TimeoutError reached the person
    as a 500 with the generic text."""
    def no_connection(*args, **kwargs):
        raise PoolTimeout("QueuePool limit of size 20 overflow 10 reached")

    monkeypatch.setattr(routes_auth, "login", no_connection)
    with TestClient(app, raise_server_exceptions=False) as other:
        response = _sign_in(other, "anyone@example.com", PASSWORD, "STUDENT")
    assert response.status_code == 503, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "SERVER_BUSY"
    assert detail["message"] != GENERIC and detail["requestId"]


def _two_factor_admin(client, db_session, backup_codes=()):
    import pyotp

    secret = pyotp.random_base32()
    user = _user(db_session, "ADMIN", totp_secret=secret)
    user.totp_backup_codes_json = json.dumps([hash_password(code) for code in backup_codes])
    db_session.commit()
    challenge = _sign_in(client, user.email, PASSWORD, "ADMIN").json()["challengeToken"]
    return user, secret, challenge


def test_a_backup_code_does_not_wait_behind_the_sign_in_queue(client, db_session, monkeypatch):
    """Backup codes are checked outside the gate: ten of them through it
    would stall every sign-in for about 17 s, and could wait ten times."""
    codes = generate_backup_codes(3)
    _user_, _secret, challenge = _two_factor_admin(client, db_session, codes)
    with _HeldGate(monkeypatch):
        response = client.post("/api/auth/2fa/verify-login", json={"challengeToken": challenge, "code": codes[2]})
    assert response.status_code == 200, response.text


def test_a_two_factor_page_whose_password_check_waited_its_whole_turn_is_busy_not_broken(
    client, db_session, monkeypatch
):
    """Regenerate Backup Codes checks the password through the gate and has
    no sign-in wording of its own, so the server-wide handler answers
    SERVER_BUSY."""
    import pyotp

    user, secret, challenge = _two_factor_admin(client, db_session)
    signed = client.post(
        "/api/auth/2fa/verify-login", json={"challengeToken": challenge, "code": pyotp.TOTP(secret).now()}
    )
    assert signed.status_code == 200, signed.text
    headers = {"x-csrf-token": client.cookies.get("se_csrf"), **_AS["ADMIN"]}
    with _HeldGate(monkeypatch):
        response = client.post(
            "/api/auth/2fa/backup-codes/regenerate", json={"password": PASSWORD, "code": "000000"}, headers=headers
        )
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "SERVER_BUSY"
    assert _gate_is_free()


# --- backup codes ------------------------------------------------------------


def test_a_backup_code_is_never_six_digits():
    """What lets a six-digit code skip the backup-code checks."""
    for code in generate_backup_codes(200):
        assert not code.isdigit()
        assert len(code) == 13 and code[8] == "-"


def test_a_wrong_six_digit_code_runs_no_backup_code_checks(client, db_session, monkeypatch):
    """Fails on 6f9223d: a mistyped authenticator code was put through all
    ten full-cost backup-code checks, about 17 s at 0.15 CPU."""
    import pyotp
    from passlib.hash import bcrypt

    secret = pyotp.random_base32()
    user = _user(db_session, "ADMIN", totp_secret=secret)
    user.totp_backup_codes_json = json.dumps([hash_password(code) for code in generate_backup_codes(3)])
    db_session.commit()
    challenge = _sign_in(client, user.email, PASSWORD, "ADMIN").json()["challengeToken"]
    wrong = next(f"{n:06d}" for n in range(1000000) if not pyotp.TOTP(secret).verify(f"{n:06d}", valid_window=1))

    checks = [0]
    real = bcrypt._calc_checksum

    def counting(self, secret_value):
        checks[0] += 1
        return real(self, secret_value)

    monkeypatch.setattr(bcrypt, "_calc_checksum", counting)
    response = client.post("/api/auth/2fa/verify-login", json={"challengeToken": challenge, "code": wrong})
    assert response.status_code == 401, response.text
    assert response.json()["detail"]["code"] == "INVALID_CODE"
    assert checks[0] == 0


# --- a password changed while the old one was being checked -------------------


def test_a_password_change_writes_nothing_if_the_password_changed_meanwhile(client, db_session, monkeypatch):
    """Fails on 6f9223d: the request proved the current password, and while
    it hashed the new one an admin's reset landed; the request then wrote
    its own password over the reset."""
    user = _user(db_session, "STUDENT", first=True)
    assert _sign_in(client, user.email, FIRST, "STUDENT").status_code == 200
    reset_hash = hash_first_password("Reset-By-Teacher-7")
    real_hash = security.pwd_context.hash
    done = []

    def hash_while_reset_lands(secret, *args, **kwargs):
        result = real_hash(secret, *args, **kwargs)
        if not done:
            done.append(True)
            elsewhere = TestingSessionLocal()
            try:
                elsewhere.get(User, user.id).password_hash = reset_hash
                elsewhere.commit()
            finally:
                elsewhere.close()
        return result

    monkeypatch.setattr(security.pwd_context, "hash", hash_while_reset_lands)
    response = _change(client, "STUDENT", FIRST, "Amber-Meadow-7315")
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "PASSWORD_CHANGED_MEANWHILE"
    assert detail["message"].endswith("If you don't know it, ask your teacher or school admin.")
    db_session.expire_all()
    stored = db_session.get(User, user.id)
    assert stored.password_hash == reset_hash
    assert stored.must_change_password is True
