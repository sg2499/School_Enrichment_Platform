"""A-030 (30 Nov 2026): an assignment's fields are checked, not stored as sent.

Proven on 7ac29c3 before the fix: 0 attempts told a child who had never
started "You've used all your attempts"; a pacing mode over 20 characters was
an unhandled database error (a 500) on Postgres, while SQLite stored it; a
malformed due date is silently ignored by term marks and the weekly report;
`available_from` is stored and read by nothing.

His decisions, 30 Nov: a due date that has already passed is refused at the
route (under #188 a set past its due date has closed, so every child who had
not started counted 0 at once); `available_from` is refused until the five-day
release that would use it is built.
"""
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

from app.models import Assignment, Chapter
from app.services.assessment_service import SCHOOL_TIMEZONE
from tests import test_learning as tl

for _suffix, _n in (("f30a", 86), ("f30b", 85), ("f30c", 84), ("f30d", 83), ("f30e", 82),
                    ("f30f", 81), ("f30g", 80), ("f30h", 79)):
    tl._CHAPTER_NUM[_suffix] = _n


def _setup(db, suffix):
    activity = tl._published_single_activity(db, suffix)
    school = tl._make_school(db, suffix)
    teacher = tl._make_teacher(db, school, suffix)
    tl._make_sectioned_student(db, school, f"{suffix}-5a", class_name="5", section="A")
    tl._assign_teacher_section(db, teacher, db.get(Chapter, activity.chapter_id).board_course_id, "A")
    db.commit()
    return activity, school, teacher


def _create(db, activity, school, **fields):
    # create_assignment_again: these tests make several accepted copies of one
    # set for one section, which the #244 guard refuses in real use.
    return tl.create_assignment_again(
        db, school=school, learning_activity=activity, assigned_by_user_id=tl._assigner(db, school),
        class_name="5", section="A", **fields)


def _refused(db, activity, school, **fields) -> str:
    with pytest.raises(HTTPException) as caught:
        _create(db, activity, school, **fields)
    db.rollback()
    assert caught.value.status_code == 422 and caught.value.detail["code"] == "VALIDATION_ERROR"
    return caught.value.detail["message"]


def _today():
    return datetime.now(SCHOOL_TIMEZONE).date()


# --- the service: every caller ---------------------------------------------

def test_attempts_outside_one_to_five_are_refused(db_session):
    activity, school, _t = _setup(db_session, "f30a")
    for bad in (0, -1, 6, 100, True):
        assert _refused(db_session, activity, school, max_attempts=bad) == \
            "Choose between 1 and 5 attempts for this practice.", bad
    for good in (1, 5):
        assert _create(db_session, activity, school, max_attempts=good).max_attempts == good


def test_the_pacing_mode_must_be_one_the_product_offers(db_session):
    activity, school, _t = _setup(db_session, "f30b")
    for bad in ("WEEKLY", "five_day", "", "X" * 25):
        assert "five-day plan or the extended plan" in _refused(db_session, activity, school, pacing_mode=bad), bad
    assert _create(db_session, activity, school, pacing_mode="EXTENDED").pacing_mode == "EXTENDED"


def test_a_due_date_must_be_a_real_plain_date(db_session):
    activity, school, _t = _setup(db_session, "f30c")
    for bad in ("2026-13-40", "next friday", "2026-12-01T10:00", "01/12/2026", "2026-2-3"):
        assert _refused(db_session, activity, school, due_date=bad) == \
            "That due date isn't a real date. Choose one from the calendar.", bad
    later = (_today() + timedelta(days=7)).isoformat()
    assert _create(db_session, activity, school, due_date=f"  {later} ").due_date == later
    assert _create(db_session, activity, school, due_date="   ").due_date is None


def test_a_start_date_is_refused_until_the_five_day_release_needs_it(db_session):
    activity, school, _t = _setup(db_session, "f30d")
    assert "start date for practice isn't available yet" in \
        _refused(db_session, activity, school, available_from=_today().isoformat())
    for empty in (None, "", "  "):
        assert _create(db_session, activity, school, available_from=empty).available_from is None


def test_the_service_still_takes_a_past_date_from_code_that_means_it(db_session):
    """The weekly-report tests set last week's due dates through this function
    on purpose; only a person setting work at the route is held to "not in the
    past". This pins where that rule lives."""
    activity, school, _t = _setup(db_session, "f30e")
    past = (_today() - timedelta(days=9)).isoformat()
    assert _create(db_session, activity, school, due_date=past).due_date == past


# --- the route: a person setting work --------------------------------------

def _post(client, headers, activity, db=None, **body):
    """Through the real route. With db given, an accepted copy is closed
    afterwards, so the next accepted post is not refused by the #244 guard
    (one open copy of a set per section)."""
    r = client.post("/api/learning/assignments", headers=headers,
                    json={"learningActivityId": activity.id, "className": "5", "section": "A", **body})
    if db is not None and r.status_code == 200:
        db.query(Assignment).filter_by(id=r.json()["id"]).update({"status": "CLOSED"})
        db.commit()
    return r


def test_the_route_refuses_a_due_date_that_has_already_passed(client, db_session):
    activity, _s, teacher = _setup(db_session, "f30f")
    headers = tl._login(client, teacher.user.email)
    yesterday = (_today() - timedelta(days=1)).isoformat()
    r = _post(client, headers, activity, dueDate=yesterday)
    assert r.status_code == 422
    assert r.json()["detail"]["message"] == "That due date has already passed. Choose today or a later date."
    assert db_session.query(Assignment).filter_by(learning_activity_id=activity.id).count() == 0
    for fine in (_today().isoformat(), (_today() + timedelta(days=3)).isoformat()):
        assert _post(client, headers, activity, db_session, dueDate=fine).status_code == 200, fine


def test_the_route_answers_a_long_pacing_mode_with_a_sentence_not_a_500(client, db_session):
    """On Postgres this was StringDataRightTruncation -- a 500."""
    activity, _s, teacher = _setup(db_session, "f30g")
    headers = tl._login(client, teacher.user.email)
    r = _post(client, headers, activity, pacingMode="X" * 25)
    assert r.status_code == 422
    assert r.json()["detail"]["message"] == "Choose the five-day plan or the extended plan for this practice."
    assert db_session.query(Assignment).filter_by(learning_activity_id=activity.id).count() == 0


def test_the_route_refuses_zero_attempts(client, db_session):
    activity, _s, teacher = _setup(db_session, "f30h")
    headers = tl._login(client, teacher.user.email)
    r = _post(client, headers, activity, maxAttempts=0)
    assert r.status_code == 422
    assert r.json()["detail"]["message"] == "Choose between 1 and 5 attempts for this practice."
    assert _post(client, headers, activity, maxAttempts=5).status_code == 200
