"""#298 (NEW-A014-1) and its backup-code twin, on a real database: one
two-factor code sent twice at the same instant is accepted once.

Before Phase 6 Batch 2 the step of the last authenticator code used was read
in Python and written later, and a backup code was taken out of a list read
before it was checked. Two requests carrying the same code at the same
moment both read the old value and both passed: two sign-ins from one code,
or two enables (or two phone moves) each writing its own set of backup
codes, of which the person kept whichever their page showed.

Each test holds both requests at a barrier right after the code has been
matched -- the moment they both used to pass -- and then lets them race.
Exactly one may succeed. The barrier gives up after a few seconds, so where
the fix makes one request wait for the other (a row lock, the password
gate) the test still finishes.

Postgres only: SQLite serialises writes and ignores row locks, so the race
cannot happen there (as test_races_a016).
"""
import os
import threading

import pyotp
import pytest
from fastapi.testclient import TestClient

from app.api import routes_auth
from app.core import security
from app.core.security import hash_password
from app.database import get_db
from app.main import app
from app.models import School, SchoolAdmin, User
from app.services import two_factor_service
from tests.conftest import TestingSessionLocal
from tests.test_totp_replay_a014_a015 import _Clock

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="a race needs a real database; SQLite serialises writes and ignores row locks",
)

PASSWORD = "Passw0rd1"
_COUNT = [0]


@pytest.fixture
def clock(monkeypatch):
    return _Clock(monkeypatch)


@pytest.fixture
def own_sessions(client):
    """Every request gets its own database session, as in production. The
    `client` fixture hands every request the test's one session, and two
    requests sharing a session cannot race."""

    def _own():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _own
    yield
    app.dependency_overrides.pop(get_db, None)


def _admin(db, *, secret: str | None) -> User:
    _COUNT[0] += 1
    school = School(name=f"Race School {_COUNT[0]} {os.getpid()}", board="CBSE", city="Pune")
    db.add(school)
    db.flush()
    user = User(
        full_name="Race Admin",
        email=f"race-{_COUNT[0]}-{threading.get_ident()}-{id(db)}@example.com",
        password_hash=hash_password(PASSWORD),
        role="ADMIN",
        totp_enabled=bool(secret),
        totp_secret=secret,
    )
    db.add(user)
    db.flush()
    db.add(SchoolAdmin(user_id=user.id, school_id=school.id))
    db.commit()
    db.refresh(user)
    return user


def _hold_after(monkeypatch, module, name, when=lambda result: True):
    """Wrap module.name so that, after it returns a result `when` accepts,
    the caller waits for the other request to get there too."""
    barrier = threading.Barrier(2)
    real = getattr(module, name)

    def held(*args, **kwargs):
        result = real(*args, **kwargs)
        if when(result):
            try:
                barrier.wait(timeout=3)
            except threading.BrokenBarrierError:
                pass
        return result

    monkeypatch.setattr(module, name, held)


def _both(*calls):
    results = [None] * len(calls)

    def run(i):
        try:
            results[i] = calls[i]()
        except Exception as e:  # noqa: BLE001 -- what happened is the point
            results[i] = e

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return results


def _challenge(email: str) -> str:
    with TestClient(app) as c:
        body = c.post("/api/auth/login", json={"identifier": email, "password": PASSWORD}).json()
    assert body.get("twoFactorRequired") is True, body
    return body["challengeToken"]


def _verify(token: str, code: str):
    with TestClient(app) as c:
        return c.post("/api/auth/2fa/verify-login", json={"challengeToken": token, "code": code})


def _statuses(results):
    return sorted(r.status_code if hasattr(r, "status_code") else repr(r) for r in results)


def test_one_authenticator_code_signs_in_once_when_sent_twice_at_once(own_sessions, db_session, clock, monkeypatch):
    """Fails on 6f9223d: both requests signed in."""
    secret = pyotp.random_base32()
    user = _admin(db_session, secret=secret)
    S = clock.base
    clock.at(S)
    tokens = [_challenge(user.email), _challenge(user.email)]
    code = pyotp.TOTP(secret).generate_otp(S)

    _hold_after(monkeypatch, routes_auth, "matched_totp_step", when=lambda step: step is not None)
    results = _both(*(lambda t=t: _verify(t, code) for t in tokens))
    assert _statuses(results) == [200, 401], [getattr(r, "text", r) for r in results]
    refused = next(r for r in results if r.status_code == 401)
    assert refused.json()["detail"]["code"] == "INVALID_CODE"


def test_one_backup_code_signs_in_once_when_sent_twice_at_once(own_sessions, db_session, monkeypatch):
    """Fails on 6f9223d: both requests signed in, each writing back the list
    it read with only its own copy of the code removed."""
    import json

    from app.core.totp import generate_backup_codes

    codes = generate_backup_codes(3)
    user = _admin(db_session, secret=pyotp.random_base32())
    user.totp_backup_codes_json = json.dumps([hash_password(c) for c in codes])
    db_session.commit()
    tokens = [_challenge(user.email), _challenge(user.email)]

    _hold_after(monkeypatch, security.pwd_context, "verify", when=bool)
    results = _both(*(lambda t=t: _verify(t, codes[1]) for t in tokens))
    assert _statuses(results) == [200, 401], [getattr(r, "text", r) for r in results]

    db_session.expire_all()
    left = json.loads(db_session.get(User, user.id).totp_backup_codes_json)
    assert len(left) == 2
    assert not any(security.pwd_context.verify(codes[1], h) for h in left)


def test_the_own_code_check_spends_one_code_once_when_used_twice_at_once(db_session, clock, monkeypatch):
    """The check behind Move To A New Phone, Regenerate Backup Codes and a
    Super Admin's own code. Fails on 6f9223d: both calls passed."""
    secret = pyotp.random_base32()
    user = _admin(db_session, secret=secret)
    S = clock.base
    clock.at(S)
    code = pyotp.TOTP(secret).generate_otp(S)
    _hold_after(monkeypatch, two_factor_service, "matched_totp_step", when=lambda step: step is not None)

    def use():
        db = TestingSessionLocal()
        try:
            proof = two_factor_service.verify_own_second_factor(
                db, db.get(User, user.id), None, code, failed_event="test.race"
            )
            db.commit()
            return proof
        finally:
            db.close()

    results = _both(use, use)
    passed = [r for r in results if r == "authenticator"]
    refused = [r for r in results if getattr(r, "status_code", None) == 400]
    assert len(passed) == 1 and len(refused) == 1, results
    assert refused[0].detail["code"] == "CODE_ALREADY_USED"


def _signed_in_client(email: str):
    c = TestClient(app)
    c.post("/api/auth/login", json={"identifier": email, "password": PASSWORD})
    return c


def test_two_enables_at_once_turn_two_factor_on_once(own_sessions, db_session, clock, monkeypatch):
    """Fails on 6f9223d: both enables answered 200, each with its own ten
    backup codes, and only the set written last works."""
    user = _admin(db_session, secret=None)
    S = clock.base
    clock.at(S)
    first = _signed_in_client(user.email)
    headers = {"x-csrf-token": first.cookies.get("se_csrf")}
    secret = first.post("/api/auth/2fa/setup", headers=headers).json()["secret"]
    second = TestClient(app)
    second.cookies.update(first.cookies)
    code = pyotp.TOTP(secret).generate_otp(S)

    _hold_after(monkeypatch, routes_auth, "matched_totp_step", when=lambda step: step is not None)
    results = _both(
        lambda: first.post("/api/auth/2fa/enable", json={"code": code}, headers=headers),
        lambda: second.post("/api/auth/2fa/enable", json={"code": code}, headers=headers),
    )
    assert _statuses(results) == [200, 409], [getattr(r, "text", r) for r in results]
    shown = next(r for r in results if r.status_code == 200).json()["backupCodes"]

    db_session.expire_all()
    import json

    stored = json.loads(db_session.get(User, user.id).totp_backup_codes_json)
    # The codes the person was shown are the ones that work.
    assert security.pwd_context.verify(shown[0], stored[0])
    first.close()
    second.close()


def test_two_phone_moves_confirmed_at_once_move_it_once(own_sessions, db_session, clock, monkeypatch):
    """Fails on 6f9223d: both confirms answered 200, each with its own ten
    backup codes."""
    old_secret = pyotp.random_base32()
    user = _admin(db_session, secret=old_secret)
    S = clock.base
    clock.at(S - 2)
    c = TestClient(app)
    token = c.post("/api/auth/login", json={"identifier": user.email, "password": PASSWORD}).json()["challengeToken"]
    signed = c.post(
        "/api/auth/2fa/verify-login", json={"challengeToken": token, "code": pyotp.TOTP(old_secret).generate_otp(S - 2)}
    )
    assert signed.status_code == 200, signed.text
    headers = {"x-csrf-token": c.cookies.get("se_csrf"), "x-auth-role": "ADMIN"}
    clock.at(S)
    started = c.post(
        "/api/auth/2fa/move/start",
        json={"password": PASSWORD, "code": pyotp.TOTP(old_secret).generate_otp(S)},
        headers=headers,
    )
    assert started.status_code == 200, started.text
    body = started.json()
    new_code = pyotp.TOTP(body["secret"]).generate_otp(S)
    other = TestClient(app)
    other.cookies.update(c.cookies)

    _hold_after(monkeypatch, routes_auth, "matched_totp_step", when=lambda step: step is not None)
    payload = {"moveToken": body["moveToken"], "code": new_code}
    results = _both(
        lambda: c.post("/api/auth/2fa/move/confirm", json=payload, headers=headers),
        lambda: other.post("/api/auth/2fa/move/confirm", json=payload, headers=headers),
    )
    assert _statuses(results) == [200, 409], [getattr(r, "text", r) for r in results]
    refused = next(r for r in results if r.status_code == 409)
    assert refused.json()["detail"]["code"] == "MOVE_EXPIRED"
    c.close()
    other.close()
