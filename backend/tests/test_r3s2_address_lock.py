"""R3-1 step 2 (7 Dec 2026): wrong passwords are counted per account AND
address, so one address guessing cannot keep the owner out.

Five wrong passwords from one address lock that address out of the account
for the role's lock length; the owner signs in from anywhere else. The
account locks for everyone only when ACCOUNT_LOCK_AFTER_WRONG_PASSWORDS
arrive from all addresses within an hour (NEW-R3S2-1). Wrong two-factor codes stay counted on the
account. Unlock, a password reset and a new sign-in slip clear every lock.
Also NEW-R3S1-2: every event the app logs has written words on Activity.
"""

import os
import re
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyotp
import pytest

from app.models import SignInFailure, User
from app.services import auth_service
from app.services.auth_service import (
    ACCOUNT_LOCK_AFTER_WRONG_PASSWORDS,
    MAX_FAILED_LOGIN_ATTEMPTS,
    WRONG_PASSWORD_WINDOW_MINUTES,
)
from tests.sign_in_helpers import lock_ends, password_count
from tests.test_learning import (
    PASSWORD,
    TEST_TOTP_SECRET,
    _assign_teacher_section,
    _login,
    _make_school,
    _make_school_admin,
    _make_sectioned_student,
    _make_teacher,
)
from tests.test_school_setup import _world as _setup_world

HOME = "203.0.113.10"
SCHOOL = "198.51.100.20"
LOCKED_SENTENCE_START = "Too many incorrect sign-in attempts. This account is locked for"


def _sign_in(client, identifier: str, password: str, address: str):
    return client.post(
        "/api/auth/login",
        json={"identifier": identifier, "password": password},
        headers={"cf-connecting-ip": address},
    )


def _guess_five_times(client, identifier: str, address: str):
    answers = [_sign_in(client, identifier, "not-the-password", address) for _ in range(MAX_FAILED_LOGIN_ATTEMPTS)]
    assert [a.status_code for a in answers[:-1]] == [401] * (MAX_FAILED_LOGIN_ATTEMPTS - 1)
    assert answers[-1].status_code == 423
    return answers[-1]


def _teacher(db, suffix: str):
    teacher = _make_teacher(db, _make_school(db, suffix), suffix)
    db.commit()
    return teacher


def test_the_owner_signs_in_from_another_address_while_one_is_locked(client, db_session):
    teacher = _teacher(db_session, "AL1")
    code = teacher.teacher_code
    locked = _guess_five_times(client, code, SCHOOL)
    assert locked.json()["detail"]["message"].startswith(LOCKED_SENTENCE_START)

    # The address that guessed stays locked, even with the right password.
    again = _sign_in(client, code, PASSWORD, SCHOOL)
    assert again.status_code == 423
    assert again.json()["detail"]["code"] == "ACCOUNT_LOCKED"
    # The owner, from home, gets in.
    assert _sign_in(client, code, PASSWORD, HOME).status_code == 200
    db_session.expire_all()
    assert db_session.get(User, teacher.user_id).locked_until is None


def test_two_addresses_in_one_ipv6_network_share_a_lock(client, db_session):
    teacher = _teacher(db_session, "AL2")
    _guess_five_times(client, teacher.teacher_code, "2001:db8:42:7::1")
    assert _sign_in(client, teacher.teacher_code, PASSWORD, "2001:db8:42:7::beef").status_code == 423
    assert _sign_in(client, teacher.teacher_code, PASSWORD, "2001:db8:42:8::1").status_code == 200


def test_the_account_locks_only_when_several_addresses_are_locked_at_once(client, db_session):
    teacher = _teacher(db_session, "AL3")
    code = teacher.teacher_code
    networks_to_lock = ACCOUNT_LOCK_AFTER_WRONG_PASSWORDS // MAX_FAILED_LOGIN_ATTEMPTS
    for n in range(networks_to_lock - 1):
        _guess_five_times(client, code, f"192.0.2.{n + 1}")
    # Two addresses locked: the account is not.
    assert _sign_in(client, code, PASSWORD, HOME).status_code == 200
    db_session.expire_all()
    assert db_session.get(User, teacher.user_id).locked_until is None

    _guess_five_times(client, code, f"192.0.2.{networks_to_lock}")
    db_session.expire_all()
    assert db_session.get(User, teacher.user_id).locked_until is not None
    blocked = _sign_in(client, code, PASSWORD, "192.0.2.200")
    assert blocked.status_code == 423
    assert blocked.json()["detail"]["message"].startswith(LOCKED_SENTENCE_START)


def test_one_address_guessing_for_hours_never_locks_the_account(client, db_session):
    """Eleven lock windows from one address: the owner is never locked out."""
    teacher = _teacher(db_session, "AL4")
    code = teacher.teacher_code
    for _ in range(11):
        _guess_five_times(client, code, SCHOOL)
        # The window runs out.
        db_session.query(SignInFailure).filter(SignInFailure.user_id == teacher.user_id).update(
            {SignInFailure.locked_until: datetime.now(UTC) - timedelta(seconds=1)}
        )
        db_session.commit()
        db_session.expire_all()
        assert db_session.get(User, teacher.user_id).locked_until is None
    assert _sign_in(client, code, PASSWORD, HOME).status_code == 200


def test_a_full_sign_in_clears_only_its_own_address(client, db_session):
    teacher = _teacher(db_session, "AL5")
    code = teacher.teacher_code
    for _ in range(3):
        _sign_in(client, code, "wrong", SCHOOL)
    for _ in range(2):
        _sign_in(client, code, "wrong", HOME)
    assert password_count(db_session, teacher.user) == 5
    assert _sign_in(client, code, PASSWORD, HOME).status_code == 200
    rows = {r.address_key: r.failed_count for r in db_session.query(SignInFailure).filter_by(user_id=teacher.user_id)}
    assert rows == {SCHOOL: 3}


def test_a_right_password_does_not_clear_the_address_before_the_second_step(client, db_session):
    db = db_session
    admin = _make_school_admin(db, _make_school(db, "AL6"), "AL6")
    db.commit()
    for _ in range(3):
        _sign_in(client, admin.email, "wrong", SCHOOL)
    challenge = _sign_in(client, admin.email, PASSWORD, SCHOOL).json()
    assert challenge["twoFactorRequired"] is True
    assert password_count(db, admin) == 3
    done = client.post(
        "/api/auth/2fa/verify-login",
        json={"challengeToken": challenge["challengeToken"], "code": pyotp.TOTP(TEST_TOTP_SECRET).now()},
        headers={"cf-connecting-ip": SCHOOL},
    )
    assert done.status_code == 200, done.text
    assert password_count(db, admin) == 0


def test_wrong_second_step_codes_still_lock_the_account_itself(client, db_session):
    db = db_session
    admin = _make_school_admin(db, _make_school(db, "AL7"), "AL7")
    db.commit()
    for n in range(MAX_FAILED_LOGIN_ATTEMPTS):
        challenge = _sign_in(client, admin.email, PASSWORD, f"192.0.2.{50 + n}").json()["challengeToken"]
        wrong = client.post(
            "/api/auth/2fa/verify-login",
            json={"challengeToken": challenge, "code": "000000"},
            headers={"cf-connecting-ip": f"192.0.2.{50 + n}"},
        )
    assert wrong.status_code == 423
    db.expire_all()
    assert db.get(User, admin.id).locked_until is not None
    assert _sign_in(client, admin.email, PASSWORD, HOME).status_code == 423


def test_unlock_clears_every_address_and_the_lists_follow(client, db_session):
    db = db_session
    school, admin, course = _setup_world(db, "AL8")
    teacher = _make_teacher(db, school, "AL8")
    _assign_teacher_section(db, teacher, course.id, "A")
    student = _make_sectioned_student(db, school, "al8", class_name="5", section="A")
    db.commit()
    code = student.student_code
    _guess_five_times(client, code, SCHOOL)
    _sign_in(client, code, "wrong", HOME)

    # The teacher's Locked Out card and the admin's People list both show it.
    teacher_headers = {**_login(client, teacher.user.email), "x-auth-role": "TEACHER"}
    listed = client.get("/api/roster/my-locked-students", headers=teacher_headers).json()["students"]
    assert [s["id"] for s in listed] == [student.user_id]
    admin_headers = {**_login(client, admin.email), "x-auth-role": "ADMIN"}
    people = client.get("/api/roster/people", params={"role": "STUDENT"}, headers=admin_headers).json()
    rows = people["people"] if isinstance(people, dict) else people
    assert next(p for p in rows if p["id"] == student.user_id)["isLocked"] is True

    teacher_headers["x-csrf-token"] = client.cookies.get("se_csrf")
    opened = client.post(f"/api/roster/my-students/{student.user_id}/unlock", headers=teacher_headers)
    assert opened.status_code == 200 and opened.json()["wasLocked"] is True and opened.json()["isLocked"] is False
    assert db.query(SignInFailure).filter_by(user_id=student.user_id).count() == 0
    assert lock_ends(db, student.user) is None
    assert _sign_in(client, code, PASSWORD, SCHOOL).status_code == 200


def test_a_password_reset_clears_every_address(client, db_session):
    db = db_session
    school = _make_school(db, "AL9")
    teacher = _make_teacher(db, school, "AL9")
    admin = _make_school_admin(db, school, "AL9")
    db.commit()
    _guess_five_times(client, teacher.teacher_code, SCHOOL)
    _sign_in(client, teacher.teacher_code, "wrong", HOME)
    headers = {**_login(client, admin.email), "x-auth-role": "ADMIN"}
    reset = client.post(f"/api/roster/people/{teacher.user_id}/reset-password", headers=headers)
    assert reset.status_code == 200, reset.text
    assert db.query(SignInFailure).filter_by(user_id=teacher.user_id).count() == 0


def test_the_unlock_script_sees_an_address_lock(client, db_session):
    teacher = _teacher(db_session, "AL10")
    _guess_five_times(client, teacher.teacher_code, SCHOOL)
    assert auth_service.is_locked_anywhere(db_session, teacher.user)
    assert 1 <= auth_service.minutes_left_anywhere(db_session, teacher.user) <= 5


def test_every_event_the_app_logs_has_written_words():
    """NEW-R3S1-2: Activity showed "Auth Login Failed Locked", made up from
    the event's own name, because nothing gave it words."""
    from app.api.routes_overviews import _EVENT_WORDS
    from app.services.pattern_store import AUDIT_APPROVE, AUDIT_LOAD

    app_dir = Path(__file__).resolve().parents[1] / "app"
    logged = set()
    for path in app_dir.rglob("*.py"):
        logged |= set(re.findall(r'log_audit_event\(\s*\w+,\s*"([a-z0-9_.]+)"', path.read_text(encoding="utf-8")))
    # Named in code rather than written at the call.
    logged |= {
        AUDIT_LOAD,
        AUDIT_APPROVE,
        "auth.login.success",
        "auth.login.success_via_backup_code",
        "auth.login.2fa_failed",
        "auth.login.2fa_failed.locked",
    }
    # NEW-P3-1: wrong codes asked for while signed in are logged under the
    # name each route hands record_failed_attempt (plus ".locked"), and the
    # server-side reset writes from scripts/.
    for failed in (
        "auth.2fa.backup_codes_regenerate_code_failed",
        "auth.2fa.move_code_failed",
        "auth.2fa.move_confirm_failed",
        "roster.two_factor_reset_code_failed",
    ):
        logged |= {failed, f"{failed}.locked"}
    logged |= {"scripts.two_factor_reset", "auth.two_factor_reset_by_operator"}
    assert len(logged) > 80
    assert sorted(name for name in logged if name not in _EVENT_WORDS) == []


@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="a race needs a real database; SQLite serialises writes",
)
def test_two_wrong_passwords_at_the_same_moment_both_count(db_session):
    from app.database import Base
    from tests.conftest import TestingSessionLocal

    Base.metadata.create_all(bind=db_session.get_bind())
    teacher = _teacher(db_session, "AL11")
    user_id = teacher.user_id
    barrier, errors = threading.Barrier(2), []

    def guess():
        db = TestingSessionLocal()
        try:
            user = db.get(User, user_id)
            barrier.wait()
            auth_service.record_password_failure(db, user, None)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            db.close()

    threads = [threading.Thread(target=guess) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert password_count(db_session, teacher.user) == 2


# --- NEW-R3S2-1 (7 Dec 2026): a cap on wrong passwords across all networks ---------------------


def _expire_every_lock(db, user_id):
    db.query(SignInFailure).filter(SignInFailure.user_id == user_id).update(
        {SignInFailure.locked_until: datetime.now(UTC) - timedelta(seconds=1)}
    )
    stored = db.get(User, user_id)
    if stored.locked_until is not None:
        stored.locked_until = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    db.expire_all()


def test_guessing_spread_thin_across_networks_locks_the_account_on_exactly_the_fifteenth(client, db_session):
    """Four guesses from each of four networks never lock any one network;
    the fifteenth wrong password overall locks the account for everyone."""
    teacher = _teacher(db_session, "CAP1")
    code = teacher.teacher_code
    answers = []
    for n in range(4):
        for _ in range(MAX_FAILED_LOGIN_ATTEMPTS - 1):
            answers.append(_sign_in(client, code, "not-the-password", f"192.0.2.{n + 30}").status_code)
    assert ACCOUNT_LOCK_AFTER_WRONG_PASSWORDS == 15
    assert answers[:14] == [401] * 14
    assert answers[14] == 423
    db_session.expire_all()
    assert db_session.get(User, teacher.user_id).locked_until is not None
    blocked = _sign_in(client, code, PASSWORD, HOME)
    assert blocked.status_code == 423
    assert blocked.json()["detail"]["message"].startswith(LOCKED_SENTENCE_START)


def test_two_networks_taking_turns_through_many_lock_windows_never_lock_the_account(client, db_session):
    teacher = _teacher(db_session, "CAP2")
    code = teacher.teacher_code
    for _ in range(4):
        _guess_five_times(client, code, SCHOOL)
        _guess_five_times(client, code, "192.0.2.77")
        _expire_every_lock(db_session, teacher.user_id)
        assert db_session.get(User, teacher.user_id).locked_until is None
    assert _sign_in(client, code, PASSWORD, HOME).status_code == 200


def test_after_the_account_lock_runs_out_one_more_wrong_password_does_not_relock_it(client, db_session):
    """When the account lock fires every count starts again, so the owner's
    own typo afterwards is just a typo."""
    teacher = _teacher(db_session, "CAP3")
    code = teacher.teacher_code
    for n in range(4):
        for _ in range(MAX_FAILED_LOGIN_ATTEMPTS - 1):
            _sign_in(client, code, "not-the-password", f"192.0.2.{n + 40}")
    db_session.expire_all()
    assert db_session.get(User, teacher.user_id).locked_until is not None
    assert password_count(db_session, teacher.user) == 0
    _expire_every_lock(db_session, teacher.user_id)
    assert _sign_in(client, code, "a-typo-1", HOME).status_code == 401
    assert _sign_in(client, code, PASSWORD, HOME).status_code == 200


def test_a_networks_count_starts_again_after_an_hour_without_a_wrong_password(client, db_session):
    teacher = _teacher(db_session, "CAP4")
    code = teacher.teacher_code
    for _ in range(MAX_FAILED_LOGIN_ATTEMPTS - 1):
        assert _sign_in(client, code, "not-the-password", SCHOOL).status_code == 401
    row = db_session.query(SignInFailure).filter_by(user_id=teacher.user_id, address_key=SCHOOL).one()
    row.updated_at = datetime.now(UTC) - timedelta(minutes=WRONG_PASSWORD_WINDOW_MINUTES + 1)
    db_session.commit()
    # Would have been the fifth: it is the first of a new count.
    assert _sign_in(client, code, "not-the-password", SCHOOL).status_code == 401
    db_session.expire_all()
    row = db_session.query(SignInFailure).filter_by(user_id=teacher.user_id, address_key=SCHOOL).one()
    assert row.failed_count == 1
    assert row.locked_until is None


def test_wrong_passwords_older_than_an_hour_do_not_count_towards_the_account_lock(client, db_session):
    teacher = _teacher(db_session, "CAP5")
    code = teacher.teacher_code
    for n in range(3):
        for _ in range(MAX_FAILED_LOGIN_ATTEMPTS - 1):
            _sign_in(client, code, "not-the-password", f"192.0.2.{n + 50}")
    db_session.query(SignInFailure).filter(SignInFailure.user_id == teacher.user_id).update(
        {SignInFailure.updated_at: datetime.now(UTC) - timedelta(minutes=WRONG_PASSWORD_WINDOW_MINUTES + 1)}
    )
    db_session.commit()
    for _ in range(MAX_FAILED_LOGIN_ATTEMPTS - 1):
        assert _sign_in(client, code, "not-the-password", "192.0.2.60").status_code == 401
    db_session.expire_all()
    assert db_session.get(User, teacher.user_id).locked_until is None
    assert _sign_in(client, code, PASSWORD, HOME).status_code == 200


def test_one_network_bursting_past_five_in_parallel_never_locks_the_account_by_itself(client, db_session):
    """Requests sent at once all pass the network's lock check before the
    slow password check, so one network's count can run past five. It
    still counts as five towards the account's total: one network alone
    must never lock the owner out everywhere (R3-1)."""
    teacher = _teacher(db_session, "CAP6")
    db_session.add(
        SignInFailure(user_id=teacher.user_id, address_key=SCHOOL, failed_count=14, updated_at=datetime.now(UTC))
    )
    db_session.commit()
    assert _sign_in(client, teacher.teacher_code, "not-the-password", SCHOOL).status_code == 423
    db_session.expire_all()
    assert db_session.get(User, teacher.user_id).locked_until is None
    assert _sign_in(client, teacher.teacher_code, PASSWORD, HOME).status_code == 200
