"""NEW-R3S1-1 (7 Dec 2026): a page that names its role is answered from that
role's session only.

Found live: a teacher signed out in a second tab while the school admin was
signed in on the same browser, and the teacher's Weekly Reports page carried
on, answered as the admin. read_session_token fell back to any session cookie
when the named role's was missing. Now every named role reads only its own
cookie (a fresh /admin tab works out which admin it is first,
lib/adminVariant.ts); a request that names no role keeps the old fallback.
"""

from datetime import timedelta

from app.models import UserSession, WeeklyReport
from app.services import weekly_report_service as service
from tests import test_learning
from tests.test_class_analytics import _world
from tests.test_learning import (
    _login,
    _make_school,
    _make_school_admin,
    _make_sectioned_student,
    _make_super_admin,
    _make_teacher,
)

test_learning._CHAPTER_NUM["NR3"] = 91

TEACHER_SENTENCE = "You're not signed in to Krama as a teacher in this browser. Sign in to carry on."
STUDENT_SENTENCE = "You're not signed in to Krama as a student in this browser. Sign in to carry on."
ADMIN_SENTENCE = "You're not signed in to Krama as an admin in this browser. Sign in to carry on."


def _me(client, role: str | None):
    headers = {"x-auth-role": role} if role else {}
    return client.get("/api/auth/me", headers=headers)


def _said(response):
    detail = response.json()["detail"]
    return detail["code"], detail["message"]


def _sign_out(client, role: str):
    """Sign Out from a page of this role, as RoleShell does."""
    csrf = client.cookies.get("se_csrf") or ""
    return client.post("/api/auth/logout", headers={"x-auth-role": role, "x-csrf-token": csrf})


def _teacher_and_admin_in_one_browser(client, db, suffix: str):
    school = _make_school(db, suffix)
    teacher = _make_teacher(db, school, suffix)
    admin = _make_school_admin(db, school, suffix)
    db.commit()
    _login(client, teacher.user.email)
    _login(client, admin.email)
    assert _me(client, "TEACHER").json()["role"] == "TEACHER"
    assert _me(client, "ADMIN").json()["role"] == "ADMIN"
    return teacher, admin


def test_a_teacher_page_after_its_own_sign_out_is_not_answered_as_the_admin(client, db_session):
    _teacher, admin = _teacher_and_admin_in_one_browser(client, db_session, "NR1")
    assert _sign_out(client, "TEACHER").status_code == 200

    ended = _me(client, "TEACHER")
    assert ended.status_code == 401
    assert _said(ended) == ("UNAUTHORIZED", TEACHER_SENTENCE)
    # The admin, signed in on the same browser, is untouched.
    still = _me(client, "ADMIN")
    assert still.status_code == 200 and still.json()["id"] == admin.id


def test_a_second_sign_out_from_that_page_leaves_the_admin_signed_in(client, db_session):
    db = db_session
    _teacher, admin = _teacher_and_admin_in_one_browser(client, db, "NR2")
    assert _sign_out(client, "TEACHER").status_code == 200

    # Another of the teacher's pages, still open, presses Sign Out too.
    again = _sign_out(client, "TEACHER")
    assert again.status_code == 401
    db.expire_all()
    admin_rows = db.query(UserSession).filter(UserSession.user_id == admin.id).all()
    assert admin_rows and all(row.revoked_at is None for row in admin_rows)
    assert client.cookies.get("se_admin_sess")
    assert _me(client, "ADMIN").status_code == 200


def test_a_teacher_page_write_after_its_sign_out_saves_nothing_as_the_admin(client, db_session):
    db = db_session
    w = _world(db, "NR3")
    admin = _make_school_admin(db, w["school"], "NR3")
    db.commit()
    _login(client, w["teacher"].user.email)
    _login(client, admin.email)
    assert _sign_out(client, "TEACHER").status_code == 200
    # The admin's page gets a fresh CSRF cookie, as the browser would.
    assert _me(client, "ADMIN").status_code == 200
    csrf = client.cookies.get("se_csrf") or ""

    last = service.monday_of(service.today()) - timedelta(weeks=1)
    params = {"classLevelId": w["assignment"].class_level_id, "section": "A", "weekStart": last.isoformat()}
    saved = client.put(
        "/api/weekly-reports/notes",
        json={**params, "sectionNote": "Typed on the teacher's page."},
        headers={"x-auth-role": "TEACHER", "x-csrf-token": csrf},
    )
    assert saved.status_code == 401
    assert _said(saved) == ("UNAUTHORIZED", TEACHER_SENTENCE)
    db.expire_all()
    assert db.query(WeeklyReport).count() == 0


def test_a_student_page_is_not_answered_as_a_teacher(client, db_session):
    db = db_session
    school = _make_school(db, "NR4")
    teacher = _make_teacher(db, school, "NR4")
    db.commit()
    _login(client, teacher.user.email)
    ended = _me(client, "STUDENT")
    assert ended.status_code == 401
    assert _said(ended) == ("UNAUTHORIZED", STUDENT_SENTENCE)


def test_an_admin_page_is_not_answered_as_a_teacher_or_a_student(client, db_session):
    db = db_session
    school = _make_school(db, "NR5")
    teacher = _make_teacher(db, school, "NR5")
    student = _make_sectioned_student(db, school, "nr5", class_name="5", section="A")
    db.commit()
    _login(client, teacher.user.email)
    _login(client, student.user.email)
    for role in ("ADMIN", "SUPER_ADMIN"):
        ended = _me(client, role)
        assert ended.status_code == 401
        assert _said(ended) == ("UNAUTHORIZED", ADMIN_SENTENCE)


def test_a_super_admin_page_is_not_answered_as_a_school_admin(client, db_session):
    db = db_session
    admin = _make_school_admin(db, _make_school(db, "NR6"), "NR6")
    db.commit()
    _login(client, admin.email)
    ended = _me(client, "SUPER_ADMIN")
    assert ended.status_code == 401
    assert _said(ended) == ("UNAUTHORIZED", ADMIN_SENTENCE)


def test_a_school_admin_page_is_not_answered_as_the_super_admin(client, db_session):
    """Both admins signed in on one browser; the school admin signs out."""
    db = db_session
    sa = _make_super_admin(db, "NR7")
    admin = _make_school_admin(db, _make_school(db, "NR7"), "NR7")
    db.commit()
    _login(client, sa.email)
    _login(client, admin.email)
    assert _me(client, "ADMIN").json()["role"] == "ADMIN"
    assert _sign_out(client, "ADMIN").status_code == 200
    ended = _me(client, "ADMIN")
    assert ended.status_code == 401
    assert _said(ended) == ("UNAUTHORIZED", ADMIN_SENTENCE)
    still = _me(client, "SUPER_ADMIN")
    assert still.status_code == 200 and still.json()["id"] == sa.id


def test_a_request_that_names_no_role_still_finds_the_only_session(client, db_session):
    """Guard: scripts and direct download links send no role."""
    db = db_session
    teacher = _make_teacher(db, _make_school(db, "NR8"), "NR8")
    db.commit()
    _login(client, teacher.user.email)
    opened = _me(client, None)
    assert opened.status_code == 200 and opened.json()["role"] == "TEACHER"
    # And with nobody signed in, the old sentence.
    client.cookies.clear()
    assert _said(_me(client, None)) == ("UNAUTHORIZED", "Please sign in to continue.")
