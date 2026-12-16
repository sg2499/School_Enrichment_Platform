"""NEW-R52-1 (16 Dec 2026): a Super Admin never gives a child an extra
practice attempt.

An extra attempt is a teaching decision about one child's practice, so it is
the school's: the section's teacher, or the school's admin. A Super Admin
runs the platform and reads a school's work without changing it, as with
marking (R5-2, the day before), Unassigned Marking (read-only, his decision
on 14 Dec) and mock papers. Shailesh asked which choice suits the product;
Claude recommended refusing and built it on his standing rule.
"""
import pytest

from app.models import AssignmentTarget, AuditLog
from app.services import teacher_assignment_service
from tests import test_practice_tracker as tpt
from tests.test_learning import _make_school_admin, _make_super_admin
from tests.test_practice_tracker import (
    _activity, _assign, _assign_teacher_section, _login, _make_school, _make_sectioned_student,
    _make_teacher, _school_year, _submit_constructed, _utc,
)

tpt._CH.update({"R521A": 367, "R521B": 368, "R521C": 369})  # 367-369: unused elsewhere (16 Dec 2026)

REFUSAL = (
    "Extra attempts are given by the school: the section's teacher or the school's admin. "
    "As Super Admin you can see this work, but not change it."
)


@pytest.fixture
def pin_today(monkeypatch):
    monkeypatch.setattr(teacher_assignment_service, "today_in_india", lambda: tpt.PINNED_TODAY)
    return tpt.PINNED_TODAY


def _world(db, tag):
    """One child who has used their only attempt, so an extra one may be
    granted."""
    activity, chapter = _activity(db, tag, constructed=True)
    school = _make_school(db, tag.lower())
    _school_year(db, school)
    teacher = _make_teacher(db, school, f"{tag.lower()}-t")
    _assign_teacher_section(db, teacher, chapter.board_course_id, "A")
    student = _make_sectioned_student(db, school, f"{tag.lower()}-s", class_name="5", section="A")
    practice = _assign(db, school, activity, teacher.user_id, created_at=_utc(2026, 11, 1), max_attempts=1)
    attempt = _submit_constructed(db, tag, practice, student)
    return school, teacher, student, practice, attempt


def _grant(client, h, practice, attempt):
    return client.post(
        f"/api/learning/assignments/{practice.id}/targets/{attempt.assignment_target_id}/grant-attempt", headers=h
    )


def _bonus(db, attempt):
    db.expire_all()
    return db.get(AssignmentTarget, attempt.assignment_target_id).bonus_attempts


def test_a_super_admin_cannot_grant_an_extra_attempt(client, db_session, pin_today):
    """Fails on 32adb78: the extra attempt was granted (200)."""
    _school, _teacher, _student, practice, attempt = _world(db_session, "R521A")
    sup = _make_super_admin(db_session, "r521a")
    h = _login(client, sup.email)
    response = _grant(client, h, practice, attempt)
    assert response.status_code == 403, response.text
    detail = response.json()["detail"]
    assert (detail["code"], detail["message"]) == ("GRANTED_BY_SCHOOL", REFUSAL)
    assert _bonus(db_session, attempt) == 0
    assert (
        db_session.query(AuditLog)
        .filter(AuditLog.event_type == "learning.attempt.extra_granted", AuditLog.user_id == sup.id)
        .count()
        == 0
    )


def test_a_super_admin_is_not_offered_the_extra_attempt_anywhere(client, db_session, pin_today):
    """Fails on 32adb78: the offer showed for a Super Admin on the
    assignment's students, the child's page and the attempt page."""
    _school, _teacher, student, practice, attempt = _world(db_session, "R521B")
    sup = _make_super_admin(db_session, "r521b")
    h = _login(client, sup.email)
    rows = client.get(f"/api/learning/tracker/assignments/{practice.id}/students", headers=h).json()
    rows = rows.get("items", rows.get("students", rows)) if isinstance(rows, dict) else rows
    child = client.get(f"/api/learning/tracker/students/{student.id}", headers=h).json()
    child_items = child.get("items") or child.get("assignments") or []
    page = client.get(f"/api/learning/tracker/attempts/{attempt.id}", headers=h).json()
    offered = {
        "assignment's students": [r["canGrantAttempt"] for r in rows],
        "child's page": [i["canGrantAttempt"] for i in child_items if "canGrantAttempt" in i],
        "attempt page": [page["target"]["canGrantAttempt"]],
    }
    # All three at once, so each page is seen failing on its own.
    assert offered == {"assignment's students": [False], "child's page": [False], "attempt page": [False]}


def test_the_schools_admin_and_the_classs_teacher_still_grant(client, db_session, pin_today):
    """(guard) The school still decides: the offer shows for them, and both
    can grant."""
    school, teacher, student, practice, attempt = _world(db_session, "R521C")

    h = _login(client, teacher.user.email)
    page = client.get(f"/api/learning/tracker/attempts/{attempt.id}", headers=h).json()
    assert page["target"]["canGrantAttempt"] is True
    granted = _grant(client, h, practice, attempt)
    assert granted.status_code == 200, granted.text
    assert _bonus(db_session, attempt) == 1

    client.cookies.clear()
    admin = _make_school_admin(db_session, school, "r521c")
    h = _login(client, admin.email)
    granted = _grant(client, h, practice, attempt)
    assert granted.status_code == 200, granted.text
    assert _bonus(db_session, attempt) == 2
