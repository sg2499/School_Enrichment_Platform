"""R5-2 (Phase 5 re-audit, 15 Dec 2026): a Super Admin never gives a child
a practice mark.

Marks come from the school: the section's teacher, or the school's admin
(who marks work no teacher can, on Unassigned Marking). Shailesh decided on
14 Dec that a Super Admin sees Unassigned Marking read-only, and the
attempt page already hides marking from a Super Admin
(frontend/components/tracker/AttemptWorkspace.tsx). But the two marking
routes let any non-teacher act, so a Super Admin's mark was accepted at any
school. Mock papers already refused (mock_sitting_service.can_mark). On
15 Dec he left the choice to Claude, who chose to refuse, as mock papers do.

Only marking changed here. Granting an extra attempt was refused to a Super
Admin the next day (NEW-R52-1, test_r52_1_grant_attempt.py); the tracker's
other flags are untouched.
"""
import json

import pytest

from app.models import AuditLog, Evaluation
from app.services import teacher_assignment_service
from tests import test_practice_tracker as tpt
from tests.test_learning import _make_school_admin, _make_super_admin
from tests.test_practice_tracker import (
    _activity, _assign, _assign_teacher_section, _login, _make_school, _make_sectioned_student,
    _make_teacher, _question, _school_year, _submit_constructed, _utc,
)

tpt._CH.update({"R52A": 361, "R52B": 362, "R52C": 363, "R52D": 364, "R52E": 365, "R52F": 366})  # 361-366: unused elsewhere (15 Dec 2026)

REFUSAL = (
    "Marks are given by the school: the section's teacher or the school's admin. "
    "As Super Admin you can see this work, but not mark it."
)
GRADES = "/api/learning/tracker/attempts/{}/grades"
REVIEWS = "/api/learning/tracker/attempts/{}/mark-reviews"


@pytest.fixture
def pin_today(monkeypatch):
    monkeypatch.setattr(teacher_assignment_service, "today_in_india", lambda: tpt.PINNED_TODAY)
    return tpt.PINNED_TODAY


def _world(db, tag, max_attempts=3):
    """A school with this year set, a teacher holding 5A, and one child's
    submitted practice with written answers waiting for marks."""
    activity, chapter = _activity(db, tag, constructed=True)
    school = _make_school(db, tag.lower())
    _school_year(db, school)
    teacher = _make_teacher(db, school, f"{tag.lower()}-t")
    _assign_teacher_section(db, teacher, chapter.board_course_id, "A")
    student = _make_sectioned_student(db, school, f"{tag.lower()}-s", class_name="5", section="A")
    practice = _assign(db, school, activity, teacher.user_id, created_at=_utc(2026, 11, 1), max_attempts=max_attempts)
    attempt = _submit_constructed(db, tag, practice, student)
    return school, teacher, attempt


def _marks(db, attempt):
    db.expire_all()
    evaluation = db.query(Evaluation).filter(Evaluation.attempt_id == attempt.id).one()
    return (evaluation.teacher_score, evaluation.final_score, evaluation.review_status)


def _audit_rows(db, user_id):
    db.expire_all()
    return (
        db.query(AuditLog)
        .filter(
            AuditLog.user_id == user_id,
            AuditLog.event_type.in_(["learning.attempt.manually_graded", "learning.attempt.marks_reviewed"]),
        )
        .count()
    )


def _refused(response):
    assert response.status_code == 403, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "MARKED_BY_SCHOOL"
    assert detail["message"] == REFUSAL


def test_a_super_admin_cannot_give_written_marks(client, db_session, pin_today):
    """Fails on 2793c2c: the mark was accepted (200)."""
    school, _teacher, attempt = _world(db_session, "R52A")
    sup = _make_super_admin(db_session, "r52a")
    before = _marks(db_session, attempt)
    h = _login(client, sup.email)
    response = client.post(
        GRADES.format(attempt.id), json={"grades": [{"questionId": _question(db_session, "R52A-Q2").id, "score": 1}]}, headers=h
    )
    _refused(response)
    assert _marks(db_session, attempt) == before
    assert _audit_rows(db_session, sup.id) == 0


def test_a_super_admin_cannot_review_automatic_marks(client, db_session, pin_today):
    """Fails on 2793c2c: the request got past the permission check. The
    refusal comes before anything in the request is looked at."""
    school, _teacher, attempt = _world(db_session, "R52B")
    sup = _make_super_admin(db_session, "r52b")
    before = _marks(db_session, attempt)
    h = _login(client, sup.email)
    response = client.post(
        REVIEWS.format(attempt.id),
        json={"reviews": [{"questionId": _question(db_session, "R52B-Q1").id, "score": 1, "reason": "Checked."}]},
        headers=h,
    )
    _refused(response)
    assert _marks(db_session, attempt) == before
    assert _audit_rows(db_session, sup.id) == 0


def test_a_super_admin_sees_the_attempt_but_is_not_offered_marking(client, db_session, pin_today):
    """Fails on 2793c2c: canGrade was true, so the API offered what it now
    refuses (the page already hid it)."""
    _school, _teacher, attempt = _world(db_session, "R52C")
    sup = _make_super_admin(db_session, "r52c")
    h = _login(client, sup.email)
    response = client.get(f"/api/learning/tracker/attempts/{attempt.id}", headers=h)
    assert response.status_code == 200, response.text
    assert response.json()["canGrade"] is False


def test_the_schools_admin_and_the_classs_teacher_still_mark(client, db_session, pin_today):
    """(guard) Marking by the school is unchanged."""
    school, teacher, attempt = _world(db_session, "R52D")
    q2, q3 = _question(db_session, "R52D-Q2"), _question(db_session, "R52D-Q3")

    h = _login(client, teacher.user.email)
    assert client.get(f"/api/learning/tracker/attempts/{attempt.id}", headers=h).json()["canGrade"] is True
    marked = client.post(GRADES.format(attempt.id), json={"grades": [{"questionId": q2.id, "score": 1}]}, headers=h)
    assert marked.status_code == 200, marked.text

    client.cookies.clear()
    admin = _make_school_admin(db_session, school, "r52d")
    h = _login(client, admin.email)
    assert client.get(f"/api/learning/tracker/attempts/{attempt.id}", headers=h).json()["canGrade"] is True
    marked = client.post(GRADES.format(attempt.id), json={"grades": [{"questionId": q3.id, "score": 1}]}, headers=h)
    assert marked.status_code == 200, marked.text
    audit = (
        db_session.query(AuditLog)
        .filter(AuditLog.event_type == "learning.attempt.manually_graded", AuditLog.user_id == admin.id)
        .one()
    )
    assert json.loads(audit.event_data_json)["attemptId"] == attempt.id


def test_a_handed_over_teacher_and_another_schools_admin_are_refused_as_before(client, db_session, pin_today):
    """(guard) The teacher who handed the class over: the same 403 as
    before. Another school's admin: 404, as before."""
    school, teacher, attempt = _world(db_session, "R52E")
    other = _make_school(db_session, "r52e-o")
    q2 = _question(db_session, "R52E-Q2")
    (row,) = teacher_assignment_service.get_current_sections_for_teacher(db_session, teacher.id)
    teacher_assignment_service.end_assignment(db_session, assignment=row, end_date=pin_today)
    db_session.commit()

    h = _login(client, teacher.user.email)
    response = client.post(GRADES.format(attempt.id), json={"grades": [{"questionId": q2.id, "score": 1}]}, headers=h)
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "READ_ONLY_HANDOVER"

    client.cookies.clear()
    stranger = _make_school_admin(db_session, other, "r52e-o")
    h = _login(client, stranger.email)
    response = client.post(GRADES.format(attempt.id), json={"grades": [{"questionId": q2.id, "score": 1}]}, headers=h)
    assert response.status_code == 404, response.text


def test_only_marking_changes_for_a_super_admin(client, db_session, pin_today):
    """(guard) Everything on the attempt page but canGrade, and the child's
    extra-attempt offer (NEW-R52-1, 16 Dec 2026), is the same for a Super
    Admin as for the school's admin."""
    # One attempt allowed and used, so the extra-attempt offer is live.
    school, _teacher, attempt = _world(db_session, "R52F", max_attempts=1)
    admin = _make_school_admin(db_session, school, "r52f")
    sup = _make_super_admin(db_session, "r52f")
    url = f"/api/learning/tracker/attempts/{attempt.id}"

    h = _login(client, admin.email)
    as_admin = client.get(url, headers=h).json()
    client.cookies.clear()
    h = _login(client, sup.email)
    as_super = client.get(url, headers=h).json()

    assert as_admin["target"]["canGrantAttempt"] is True
    assert as_super["target"]["canGrantAttempt"] is False
    as_admin["target"].pop("canGrantAttempt"), as_super["target"].pop("canGrantAttempt")
    assert as_super["target"] == as_admin["target"]
    as_admin.pop("canGrade"), as_super.pop("canGrade")
    assert as_super == as_admin
