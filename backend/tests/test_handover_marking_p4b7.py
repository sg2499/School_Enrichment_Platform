"""Phase 4 Batch 7 (#277, 10 Dec 2026): who sees and marks a class's work
after its teacher changes.

Before: a teacher read practice they set or that was set while they taught
the class (Shailesh's 20 Aug 2026 rule). The teacher who took a class over
mid-year saw nothing set before they arrived, so a child's written answer on
it -- even one handed in after the change -- could be marked only by an
admin, through the API. Mock papers already let the class's current teacher
read its earlier papers (Phase 3 D10), with no limit in time.

Now, Shailesh 10 Dec 2026, for practice and mock papers alike:
  * the class's teacher now sees and marks everything set for it from the
    start of the current school year (the school's own year when it has set
    one up, otherwise 1 April), including correcting a mark the previous
    teacher gave, audited;
  * a new year's teacher does not see last year's children's work;
  * every teacher keeps what was set while they taught a class, so a teacher
    who keeps a class year after year still sees their own past years;
  * the outgoing teacher's view is unchanged: read-only.
"""
import json
from datetime import date, timedelta

import pytest

from app.models import AcademicYear, AttemptAnswer, AuditLog, ClassLevel, TeacherSectionAssignment
from app.services import mock_paper_service, teacher_assignment_service
from app.services.practice_access_service import resolve_viewer
from tests import test_practice_tracker as tpt
from tests.test_files_and_paper_access_batch_a import _handed_over, _refused, _visible
from tests.test_practice_tracker import (
    _activity,
    _assign,
    _assign_teacher_section,
    _handover,
    _login,
    _make_school,
    _make_sectioned_student,
    _make_teacher,
    _question,
    _school_year,
    _submit_constructed,
    _utc,
)

tpt._CH.update({"HOM1": 71, "HOM2": 72, "HOM3": 73, "HOM4": 74})


@pytest.fixture
def pin_today(monkeypatch):
    """Today pinned inside the 2026-27 school year (see test_practice_tracker.pin_today)."""
    monkeypatch.setattr(teacher_assignment_service, "today_in_india", lambda: tpt.PINNED_TODAY)
    return tpt.PINNED_TODAY


def _grade(client, headers, attempt, question, score):
    return client.post(
        f"/api/learning/tracker/attempts/{attempt.id}/grades",
        json={"grades": [{"questionId": question.id, "score": score}]},
        headers=headers,
    )


# --- the school year ----------------------------------------------------------------------------


def test_the_school_year_starts_on_the_schools_own_date_or_on_1_april(db_session):
    school = _make_school(db_session, "hom-year")
    start = teacher_assignment_service.school_year_start
    assert start(db_session, school.id, today=date(2026, 12, 10)) == date(2026, 4, 1)
    assert start(db_session, school.id, today=date(2027, 3, 31)) == date(2026, 4, 1)
    assert start(db_session, school.id, today=date(2027, 4, 1)) == date(2027, 4, 1)
    db_session.add(AcademicYear(school_id=school.id, label="2026-27 old", start_date=date(2025, 6, 1),
                                end_date=date(2026, 5, 31), is_current=False))
    db_session.add(AcademicYear(school_id=school.id, label="2026-27", start_date=date(2026, 6, 10),
                                end_date=date(2027, 4, 30), is_current=True))
    db_session.commit()
    assert start(db_session, school.id, today=date(2026, 12, 10)) == date(2026, 6, 10)


def test_the_schools_year_counts_only_while_today_is_inside_it(db_session):
    """A school that never rolls its year over must not go on showing last
    year's children's work to next year's teacher; one that marks next year
    current early must not hide this year's work from a mid-year takeover."""
    school = _make_school(db_session, "hom-stale")
    start = teacher_assignment_service.school_year_start
    db_session.add(AcademicYear(school_id=school.id, label="2026-27", start_date=date(2026, 4, 1),
                                end_date=date(2027, 3, 31), is_current=True))
    db_session.commit()
    # Not rolled over: on 10 May 2027 the 2026-27 year has ended -> 1 Apr 2027.
    assert start(db_session, school.id, today=date(2027, 5, 10)) == date(2027, 4, 1)

    early = _make_school(db_session, "hom-early")
    db_session.add(AcademicYear(school_id=early.id, label="2027-28", start_date=date(2027, 4, 1),
                                end_date=date(2028, 3, 31), is_current=True))
    db_session.add(AcademicYear(school_id=early.id, label="2026-27", start_date=date(2026, 4, 1),
                                end_date=date(2027, 3, 31), is_current=False))
    db_session.commit()
    # Next year marked current in February: this year's dates still rule.
    assert start(db_session, early.id, today=date(2027, 2, 15)) == date(2026, 4, 1)

    only_next = _make_school(db_session, "hom-next")
    db_session.add(AcademicYear(school_id=only_next.id, label="2027-28", start_date=date(2027, 4, 1),
                                end_date=date(2028, 3, 31), is_current=True))
    db_session.commit()
    # Only next year set up, in February: 1 April of this school year.
    assert start(db_session, only_next.id, today=date(2027, 2, 15)) == date(2026, 4, 1)


# --- practice -----------------------------------------------------------------------------------


def test_the_new_teacher_corrects_a_mark_the_previous_teacher_gave_and_it_is_logged(client, db_session, pin_today):
    activity, chapter = _activity(db_session, "HOM1", constructed=True)
    school = _make_school(db_session, "hom1")
    _school_year(db_session, school)
    outgoing = _make_teacher(db_session, school, "hom1-out")
    incoming = _make_teacher(db_session, school, "hom1-in")
    student = _make_sectioned_student(db_session, school, "hom1-a", class_name="5", section="A")
    row = _assign_teacher_section(db_session, outgoing, chapter.board_course_id, "A")
    practice = _assign(db_session, school, activity, outgoing.user_id, created_at=_utc(2026, 7, 1))
    attempt = _submit_constructed(db_session, "HOM1", practice, student)
    q2 = _question(db_session, "HOM1-Q2")

    headers = _login(client, outgoing.user.email)
    assert _grade(client, headers, attempt, q2, 0).status_code == 200

    teacher_assignment_service.transfer_teacher(
        db_session, assignment=row, new_teacher_id=incoming.id,
        transfer_date=teacher_assignment_service.today_in_india(), admin_user_id=None,
    )
    db_session.commit()

    client.cookies.clear()
    headers = _login(client, incoming.user.email)
    corrected = _grade(client, headers, attempt, q2, 1)
    assert corrected.status_code == 200, corrected.text
    answer = db_session.query(AttemptAnswer).filter_by(attempt_id=attempt.id, question_id=q2.id).one()
    db_session.refresh(answer)
    assert answer.manual_score == 1
    logged = db_session.query(AuditLog).filter_by(user_id=incoming.user_id, event_type="learning.attempt.manually_graded").all()
    assert len(logged) == 1
    # The row keeps both marks, so the correction can be traced.
    change = json.loads(logged[0].event_data_json)["grades"][0]
    assert (change["questionId"], change["previousScore"], change["score"]) == (q2.id, 0, 1)

    # (guard) The previous teacher can no longer change it.
    client.cookies.clear()
    headers = _login(client, outgoing.user.email)
    refused = _grade(client, headers, attempt, q2, 0)
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "READ_ONLY_HANDOVER"


def test_a_new_years_teacher_does_not_see_last_years_practice(client, db_session, pin_today):
    activity, chapter = _activity(db_session, "HOM2", constructed=True)
    school = _make_school(db_session, "hom2")
    _school_year(db_session, school)  # 1 Apr 2026
    outgoing = _make_teacher(db_session, school, "hom2-out")
    incoming = _make_teacher(db_session, school, "hom2-in")
    _make_sectioned_student(db_session, school, "hom2-a", class_name="5", section="A")
    _handover(db_session, outgoing, incoming, chapter.board_course_id)  # 20 Aug 2026
    last_year = _assign(db_session, school, activity, outgoing.user_id, created_at=_utc(2026, 3, 15))
    this_year = _assign(db_session, school, activity, outgoing.user_id, created_at=_utc(2026, 7, 1))

    headers = _login(client, incoming.user.email)
    listed = {r["id"] for r in client.get("/api/learning/tracker/assignments", headers=headers).json()["items"]}
    assert this_year.id in listed and last_year.id not in listed
    assert client.get(f"/api/learning/tracker/assignments/{last_year.id}", headers=headers).status_code == 404
    assert client.get(f"/api/learning/assignments/{last_year.id}/targets", headers=headers).status_code == 404

    # (guard) The teacher who set it still reads it.
    client.cookies.clear()
    headers = _login(client, outgoing.user.email)
    assert client.get(f"/api/learning/tracker/assignments/{last_year.id}", headers=headers).status_code == 200


def test_a_teacher_who_keeps_a_class_year_after_year_still_sees_their_past_years(client, db_session, pin_today):
    """(guard) Passes on the old rule too: a teacher's own windows always
    reached back. It pins that the school-year limit never takes them away."""
    activity, chapter = _activity(db_session, "HOM3")
    school = _make_school(db_session, "hom3")
    _school_year(db_session, school)  # 1 Apr 2026
    keeper = _make_teacher(db_session, school, "hom3-keep")
    newcomer = _make_teacher(db_session, school, "hom3-new")
    _make_sectioned_student(db_session, school, "hom3-a", class_name="5", section="A")
    level = db_session.query(ClassLevel).filter(ClassLevel.code == "5").first()
    course = chapter.board_course_id
    db_session.add_all([
        TeacherSectionAssignment(school_id=school.id, teacher_id=keeper.id, class_level_id=level.id, section="A",
                                 board_course_id=course, start_date=date(2025, 4, 1), end_date=date(2026, 4, 1)),
        TeacherSectionAssignment(school_id=school.id, teacher_id=keeper.id, class_level_id=level.id, section="A",
                                 board_course_id=course, start_date=date(2026, 4, 1)),
    ])
    db_session.commit()
    # An admin set it last school year, while the keeper taught 5A.
    last_year = _assign(db_session, school, activity, None, created_at=_utc(2025, 9, 1))

    headers = _login(client, keeper.user.email)
    assert client.get(f"/api/learning/tracker/assignments/{last_year.id}", headers=headers).status_code == 200

    # A different teacher taking 5A over now does not.
    current = db_session.query(TeacherSectionAssignment).filter_by(teacher_id=keeper.id, end_date=None).one()
    teacher_assignment_service.transfer_teacher(
        db_session, assignment=current, new_teacher_id=newcomer.id,
        transfer_date=teacher_assignment_service.today_in_india(), admin_user_id=None,
    )
    db_session.commit()
    client.cookies.clear()
    headers = _login(client, newcomer.user.email)
    assert client.get(f"/api/learning/tracker/assignments/{last_year.id}", headers=headers).status_code == 404


def test_after_a_second_change_the_middle_teacher_keeps_only_their_own_window(client, db_session, pin_today):
    activity, chapter = _activity(db_session, "HOM4")
    school = _make_school(db_session, "hom4")
    _school_year(db_session, school)
    first = _make_teacher(db_session, school, "hom4-1")
    middle = _make_teacher(db_session, school, "hom4-2")
    third = _make_teacher(db_session, school, "hom4-3")
    other_section = _make_teacher(db_session, school, "hom4-b")
    _make_sectioned_student(db_session, school, "hom4-a", class_name="5", section="A")
    _make_sectioned_student(db_session, school, "hom4-bb", class_name="5", section="B")
    _assign_teacher_section(db_session, other_section, chapter.board_course_id, "B")
    _handover(db_session, first, middle, chapter.board_course_id)  # 20 Aug 2026
    before_middle = _assign(db_session, school, activity, first.user_id, created_at=_utc(2026, 7, 1))
    during_middle = _assign(db_session, school, activity, middle.user_id, created_at=_utc(2026, 9, 1))
    held = db_session.query(TeacherSectionAssignment).filter_by(teacher_id=middle.id, end_date=None).one()
    teacher_assignment_service.transfer_teacher(
        db_session, assignment=held, new_teacher_id=third.id,
        transfer_date=teacher_assignment_service.today_in_india(), admin_user_id=None,
    )
    db_session.commit()

    def listed(teacher):
        client.cookies.clear()
        headers = _login(client, teacher.user.email)
        return {r["id"]: r["canAct"] for r in client.get("/api/learning/tracker/assignments", headers=headers).json()["items"]}

    assert listed(middle) == {during_middle.id: False}
    assert listed(third) == {before_middle.id: True, during_middle.id: True}
    assert listed(first) == {before_middle.id: False}
    # (guard) A teacher of another section sees none of 5A's.
    assert listed(other_section) == {}


# --- mock papers: the same school-year limit ------------------------------------------------------


def test_a_new_years_teacher_does_not_see_last_years_mock_papers(client, db_session):
    db = db_session
    h = _handed_over(db, "HOM5")
    n, r, earlier, later, school = h["n"], h["r"], h["earlier"], h["later"], h["school"]
    # Move the school year so `earlier` (ten days ago) falls in last year.
    year = db.query(AcademicYear).filter_by(school_id=school.id, is_current=True).one()
    year.start_date = date.today() - timedelta(days=5)
    db.commit()
    n = resolve_viewer(db, h["newcomer"].user)
    r = resolve_viewer(db, h["former"].user)

    _refused(lambda: mock_paper_service.detail(db, n, earlier.id), 404)
    db.rollback()
    listed_n, rolled_n = _visible(db, n, school.id)
    assert earlier.id not in listed_n and earlier.id not in rolled_n
    assert later.id in listed_n and later.id in rolled_n
    # (guard) The teacher who made it while teaching 5A still reads it.
    assert mock_paper_service.detail(db, r, earlier.id)["id"] == earlier.id


def test_the_new_teacher_opens_a_childs_uploaded_working_and_sees_it_in_class_analytics(client, db_session, pin_today):
    """Everything that reads through the practice rule follows it: a PDF a
    child attached to a written answer, and the Class Analytics sets."""
    from app.services import analytics_service
    from tests.test_answer_attachments import _pdf, _put, _setup, _signed_in

    tpt._CH["HOM6"] = 76
    db = db_session
    world = _setup(db, "HOM6", "hom6")  # world.teacher teaches 5A from 1 Apr 2026
    world.assignment.created_at = _utc(2026, 7, 1)
    db.commit()
    incoming = _make_teacher(db, world.school, "hom6-in")
    student_c, student_h = _signed_in(world.student.user.email)
    target = tpt._target(db, world.assignment, world.student)
    attempt = student_c.post("/api/learning/attempts", json={"assignmentTargetId": target.id}, headers=student_h).json()
    uploaded = _put(student_c, student_h, attempt["id"], world.q2.id, _pdf(1)).json()["attachment"]
    held = db.query(TeacherSectionAssignment).filter_by(teacher_id=world.teacher.id, end_date=None).one()
    teacher_assignment_service.transfer_teacher(
        db, assignment=held, new_teacher_id=incoming.id, transfer_date=pin_today, admin_user_id=None,
    )
    db.commit()

    browser, headers = _signed_in(incoming.user.email)
    assert browser.get(f"/api/attachments/{uploaded['id']}", headers=headers).status_code == 200

    viewer = resolve_viewer(db, incoming.user)
    scope = analytics_service.parse_scope(f"{held.class_level_id}|A|{held.board_course_id}")
    sets = analytics_service.practice_sets(db, viewer, scope)["sets"]
    assert [s["learningActivityId"] for s in sets] == [world.assignment.learning_activity_id]


def test_the_change_dialog_counts_only_this_years_waiting_work(db_session, pin_today):
    """The dialog says the new teacher marks what is waiting, so it counts
    only what they will be able to open: this school year's."""
    tpt._CH["HOM7"] = 77
    activity, chapter = _activity(db_session, "HOM7", constructed=True)
    school = _make_school(db_session, "hom7")
    teacher = _make_teacher(db_session, school, "hom7")
    student = _make_sectioned_student(db_session, school, "hom7-a", class_name="5", section="A")
    row = _assign_teacher_section(db_session, teacher, chapter.board_course_id, "A")
    last_year = _assign(db_session, school, activity, teacher.user_id, created_at=_utc(2026, 3, 15))
    this_year = _assign(db_session, school, activity, teacher.user_id, created_at=_utc(2026, 7, 1))
    _submit_constructed(db_session, "HOM7", last_year, student)
    _submit_constructed(db_session, "HOM7", this_year, student)
    assert teacher_assignment_service.waiting_counts(db_session, row) == (1, 0)
