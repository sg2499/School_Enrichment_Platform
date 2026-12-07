"""A-021 (1 Dec 2026): a child can lock out a classmate or the teacher.

Sign-in codes run in order within a school, so a child who types a
classmate's code -- or the teacher's -- five times with a wrong password
locked that person out for 15 minutes, and only a password reset opened the
account sooner. Shailesh's decisions:

  * D1: the lock lasts 2 minutes for a student, 5 for a teacher, and stays
    15 for admins and Super Admins (who alone have two-factor, whose wrong
    codes lock through the same counter);
  * D2: a teacher may unlock their own current students; a school admin may
    unlock their own school's teachers and students (a Super Admin anyone).
    Unlocking changes nothing else -- not the password, not the sessions.

And, from the advisor at PLAN: an unlock on an account that is not locked
changes nothing, so a count of one to four wrong passwords survives it.
"""
from datetime import datetime, timedelta, timezone

import pyotp

from app.models import AuditLog, User, UserSession
from app.services.auth_service import MAX_FAILED_LOGIN_ATTEMPTS
from tests.sign_in_helpers import lock_ends
from tests.test_learning import (
    PASSWORD,
    TEST_TOTP_SECRET,
    _assign_teacher_section,
    _get_or_create_board_course,
    _login,
    _make_school,
    _make_school_admin,
    _make_sectioned_student,
    _make_super_admin,
    _make_teacher,
)


def _aware(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _lock(db, user: User, minutes: int = 2):
    user.failed_login_attempts = MAX_FAILED_LOGIN_ATTEMPTS
    user.locked_until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    db.commit()


def _fail_five_times(client, identifier: str):
    last = None
    for _ in range(MAX_FAILED_LOGIN_ATTEMPTS):
        last = client.post("/api/auth/login", json={"identifier": identifier, "password": "Wrong-password-1"})
    return last


def _minutes_locked(db, user: User) -> float:
    """How long the lock that wrong passwords began still runs (it is on the
    address since R3-1; tests/sign_in_helpers.py)."""
    return (lock_ends(db, user) - datetime.now(timezone.utc)).total_seconds() / 60


def _body(response) -> dict:
    """An error body without its per-request id."""
    detail = dict(response.json()["detail"])
    detail.pop("requestId", None)
    return detail


def _class_world(db, suffix: str):
    """A school with one teacher of 5A, a student in 5A, one in 5B, a
    teacher who used to teach 5C, and a student there."""
    school = _make_school(db, suffix)
    course, _discipline, _version = _get_or_create_board_course(db, suffix)
    teacher = _make_teacher(db, school, f"{suffix}-t")
    _assign_teacher_section(db, teacher, course.id, "A")
    ended = _assign_teacher_section(db, teacher, course.id, "C")
    ended.end_date = datetime.now(timezone.utc).date()
    db.commit()
    mine = _make_sectioned_student(db, school, f"{suffix}-a", class_name="5", section="A")
    other_section = _make_sectioned_student(db, school, f"{suffix}-b", class_name="5", section="B")
    former_section = _make_sectioned_student(db, school, f"{suffix}-c", class_name="5", section="C")
    return school, teacher, mine, other_section, former_section


# --- D1: how long the lock lasts --------------------------------------------------------------


def test_a_student_is_locked_for_two_minutes_and_told_to_ask_their_teacher(client, db_session):
    school = _make_school(db_session, "LK1")
    student = _make_sectioned_student(db_session, school, "LK1", class_name="5", section="A")

    response = _fail_five_times(client, student.student_code)
    assert response.status_code == 423
    message = response.json()["detail"]["message"]
    assert "locked for 2 minutes" in message and "ask your teacher" in message
    assert 1.5 < _minutes_locked(db_session, student.user) <= 2.01

    # The next try, while locked, says the same who-to-ask.
    again = client.post("/api/auth/login", json={"identifier": student.student_code, "password": PASSWORD})
    assert again.status_code == 423
    assert "ask your teacher" in again.json()["detail"]["message"]


def test_a_teacher_is_locked_for_five_minutes_and_told_to_ask_the_school_admin(client, db_session):
    school = _make_school(db_session, "LK2")
    teacher = _make_teacher(db_session, school, "LK2")

    response = _fail_five_times(client, teacher.teacher_code)
    assert response.status_code == 423
    message = response.json()["detail"]["message"]
    assert "locked for 5 minutes" in message and "ask your school admin" in message
    assert 4.5 < _minutes_locked(db_session, teacher.user) <= 5.01


def test_an_admin_is_still_locked_for_fifteen_minutes(client, db_session):
    """(guard) Admins keep the strictest wall; R3-3 names who can unlock."""
    school = _make_school(db_session, "LK3")
    admin = _make_school_admin(db_session, school, "LK3")

    response = _fail_five_times(client, admin.email)
    assert response.status_code == 423
    assert response.json()["detail"]["message"] == (
        "Too many incorrect sign-in attempts. This account is locked for 15 minutes. "
        "Try again after that, or ask your platform administrator to unlock it now."
    )
    assert 14.5 < _minutes_locked(db_session, admin) <= 15.01


def test_wrong_two_factor_codes_still_lock_an_admin_for_fifteen_minutes(client, db_session):
    """(guard) The two-factor lockout is unchanged."""
    school = _make_school(db_session, "LK4")
    admin = _make_school_admin(db_session, school, "LK4")
    challenge = client.post("/api/auth/login", json={"identifier": admin.email, "password": PASSWORD}).json()
    good = pyotp.TOTP(TEST_TOTP_SECRET).now()
    wrong = "000000" if good != "000000" else "111111"
    last = None
    for _ in range(MAX_FAILED_LOGIN_ATTEMPTS):
        last = client.post(
            "/api/auth/2fa/verify-login", json={"challengeToken": challenge["challengeToken"], "code": wrong}
        )
    assert last.status_code == 423
    assert 14.5 < _minutes_locked(db_session, admin) <= 15.01


# --- D2: the teacher unlocks their own current students --------------------------------------


def test_a_teacher_unlocks_their_own_student_and_nothing_else_changes(client, db_session):
    db = db_session
    _school, teacher, mine, _b, _c = _class_world(db, "UL1")
    # The student has a live session elsewhere, and a known password.
    session = UserSession(user_id=mine.user.id)
    db.add(session)
    db.commit()
    password_hash = mine.user.password_hash
    _lock(db, mine.user)

    headers = {**_login(client, teacher.user.email), "x-auth-role": "TEACHER"}
    body = client.get("/api/roster/my-locked-students", headers=headers).json()
    listed = body["students"]
    assert [s["id"] for s in listed] == [mine.user.id]
    # Name and class only -- not the sign-in code -- and the student lock's
    # length, so the card names no number of its own.
    assert listed[0] == {"id": mine.user.id, "fullName": "Student UL1-a", "className": "5", "section": "A"}
    assert body["lockMinutes"] == 2

    response = client.post(f"/api/roster/my-students/{mine.user.id}/unlock", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"id": mine.user.id, "wasLocked": True, "isLocked": False}

    db.expire_all()
    stored = db.get(User, mine.user.id)
    assert stored.locked_until is None and stored.failed_login_attempts == 0
    assert stored.password_hash == password_hash
    assert db.get(UserSession, session.id).revoked_at is None
    events = {
        (a.event_type, a.user_id)
        for a in db.query(AuditLog).filter(
            AuditLog.event_type.in_(["roster.person_unlocked", "auth.unlocked_by_staff"]),
            AuditLog.user_id.in_([teacher.user.id, mine.user.id]),
        )
    }
    assert events == {("roster.person_unlocked", teacher.user.id), ("auth.unlocked_by_staff", mine.user.id)}

    # The student can sign in at once with their own password.
    assert client.post("/api/auth/login", json={"identifier": mine.student_code, "password": PASSWORD}).status_code == 200
    assert client.get("/api/roster/my-locked-students", headers=headers).json()["students"] == []


def test_a_teacher_cannot_unlock_anyone_outside_their_current_sections(client, db_session):
    db = db_session
    school, teacher, _mine, other_section, former_section = _class_world(db, "UL2")
    elsewhere = _make_sectioned_student(db, _make_school(db, "UL2-x"), "UL2-x", class_name="5", section="A")
    colleague = _make_teacher(db, school, "UL2-colleague")
    admin = _make_school_admin(db, school, "UL2-admin")
    for user in (other_section.user, former_section.user, elsewhere.user, colleague.user, admin):
        _lock(db, user)

    headers = {**_login(client, teacher.user.email), "x-auth-role": "TEACHER"}
    made_up = client.post("/api/roster/my-students/no-such-account/unlock", headers=headers)
    assert made_up.status_code == 404
    for user in (other_section.user, former_section.user, elsewhere.user, colleague.user, admin):
        response = client.post(f"/api/roster/my-students/{user.id}/unlock", headers=headers)
        # Word for word what a made-up id gets: nothing is confirmed.
        assert (response.status_code, _body(response)) == (404, _body(made_up)), user.full_name
        db.expire_all()
        assert db.get(User, user.id).locked_until is not None

    # None of them is in the teacher's list either.
    assert client.get("/api/roster/my-locked-students", headers=headers).json()["students"] == []


def test_unlocking_an_account_that_is_not_locked_changes_nothing(client, db_session):
    """A count of one to four wrong passwords survives: otherwise this action
    could wipe the count before every fifth guess and the lock would never
    come (advisor, PLAN)."""
    db = db_session
    _school, teacher, mine, _b, _c = _class_world(db, "UL3")
    mine.user.failed_login_attempts = 4
    db.commit()

    headers = {**_login(client, teacher.user.email), "x-auth-role": "TEACHER"}
    response = client.post(f"/api/roster/my-students/{mine.user.id}/unlock", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"id": mine.user.id, "wasLocked": False, "isLocked": False}
    db.expire_all()
    assert db.get(User, mine.user.id).failed_login_attempts == 4
    assert (
        db.query(AuditLog)
        .filter(AuditLog.event_type == "roster.person_unlocked", AuditLog.user_id == teacher.user.id)
        .count()
        == 0
    )

    # And a lock that has already run out is not "unlocked" either.
    stored = db.get(User, mine.user.id)
    stored.failed_login_attempts = 5
    stored.locked_until = datetime.now(timezone.utc) - timedelta(seconds=5)
    db.commit()
    again = client.post(f"/api/roster/my-students/{mine.user.id}/unlock", headers=headers)
    assert again.json()["wasLocked"] is False


# --- D2: the school admin unlocks their own school's teachers and students -------------------


def test_a_school_admin_unlocks_their_own_teachers_and_students(client, db_session):
    db = db_session
    school, teacher, mine, _b, _c = _class_world(db, "UL4")
    admin = _make_school_admin(db, school, "UL4-admin")
    _lock(db, teacher.user, 5)
    _lock(db, mine.user)

    headers = {**_login(client, admin.email), "x-auth-role": "ADMIN"}
    people = {p["id"]: p for p in client.get("/api/roster/people", headers=headers).json()["people"]}
    assert people[teacher.user.id]["isLocked"] is True and people[mine.user.id]["isLocked"] is True
    assert people[admin.id]["isLocked"] is False

    for target in (teacher.user, mine.user):
        response = client.post(f"/api/roster/people/{target.id}/unlock", headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["wasLocked"] is True
    people = {p["id"]: p for p in client.get("/api/roster/people", headers=headers).json()["people"]}
    assert people[teacher.user.id]["isLocked"] is False and people[mine.user.id]["isLocked"] is False


def test_a_school_admin_is_refused_what_a_password_reset_refuses(client, db_session):
    """Another school's people, and admins: the same answer reset-password
    gives for the same account (one rule, _manageable_account), so the two
    change together. Since Phase 3 Group 6 (A-022, 2 Dec 2026) another
    school's person is a 404, like a made-up id; a fellow admin of the same
    school keeps its 403."""
    db = db_session
    school = _make_school(db, "UL5")
    admin = _make_school_admin(db, school, "UL5-admin")
    fellow_admin = _make_school_admin(db, school, "UL5-admin2")
    other_school = _make_school(db, "UL5-x")
    stranger = _make_sectioned_student(db, other_school, "UL5-x", class_name="5", section="A")
    for user in (fellow_admin, stranger.user):
        _lock(db, user)

    headers = {**_login(client, admin.email), "x-auth-role": "ADMIN"}
    for target, status in ((fellow_admin, 403), (stranger.user, 404)):
        unlock = client.post(f"/api/roster/people/{target.id}/unlock", headers=headers)
        reset = client.post(f"/api/roster/people/{target.id}/reset-password", headers=headers)
        assert unlock.status_code == reset.status_code == status
        db.expire_all()
        assert db.get(User, target.id).locked_until is not None


def test_a_super_admin_unlocks_a_school_admin(client, db_session):
    db = db_session
    school = _make_school(db, "UL6")
    admin = _make_school_admin(db, school, "UL6-admin")
    super_admin = _make_super_admin(db, "UL6")
    _lock(db, admin, 15)

    headers = {**_login(client, super_admin.email), "x-auth-role": "SUPER_ADMIN"}
    response = client.post(f"/api/roster/people/{admin.id}/unlock", headers=headers)
    assert response.status_code == 200 and response.json()["wasLocked"] is True
    db.expire_all()
    assert db.get(User, admin.id).locked_until is None


def test_the_teachers_students_are_matched_as_the_setup_import_stores_them(client, db_session):
    """The setup import stores a student's class both as its code and as
    class_level_id (school_setup_service.apply_plan). A student matched by
    the level alone -- even with an unexpected class_name -- is the
    teacher's only in the teacher's own section; another class is not."""
    from app.models import ClassLevel

    db = db_session
    school, teacher, _mine, _b, _c = _class_world(db, "UL7")
    level = db.query(ClassLevel).filter(ClassLevel.code == "5").first()

    by_level_mine = _make_sectioned_student(db, school, "UL7-lvl-a", class_name="V", section="a ")
    by_level_mine.class_level_id = level.id
    by_level_other = _make_sectioned_student(db, school, "UL7-lvl-b", class_name="5", section="B")
    by_level_other.class_level_id = level.id
    class_six = _make_sectioned_student(db, school, "UL7-six", class_name="6", section="A")
    db.commit()
    for student in (by_level_mine, by_level_other, class_six):
        _lock(db, student.user)

    headers = {**_login(client, teacher.user.email), "x-auth-role": "TEACHER"}
    listed = [s["id"] for s in client.get("/api/roster/my-locked-students", headers=headers).json()["students"]]
    assert listed == [by_level_mine.user.id]

    assert client.post(f"/api/roster/my-students/{by_level_mine.user.id}/unlock", headers=headers).status_code == 200
    for student in (by_level_other, class_six):
        assert client.post(f"/api/roster/my-students/{student.user.id}/unlock", headers=headers).status_code == 404
