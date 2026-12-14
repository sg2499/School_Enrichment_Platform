"""NEW-P4-4 (14 Dec 2026): Marking Without a Teacher.

Under #277 a section's teacher now marks everything set for it this school
year, and every teacher keeps read-only sight of what they set. Written work
that falls outside that rule -- a section with no teacher, work set last
school year whose teacher has left the class, practice for chosen students
whose teacher has gone -- could be marked only by an admin, through the API,
and nothing told the admin it was there. Shailesh, 14 Dec 2026: a school
admin sees and marks it on Marking Without a Teacher; a Super Admin sees the
list for one school at a time and marks nothing; the dashboard and the
change and deactivate dialogs point at it; a mock paper's marking audit
keeps each answer's mark before and after (NEW-P44-2); a timed-out mock
sitting nobody has opened is counted (NEW-P44-1).
"""
import json
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi import HTTPException

from app.models import AcademicYear, AuditLog, ClassLevel, Teacher, TeacherSectionAssignment, User
from app.models.papers import MockPaperSitting
from app.services import mock_paper_service, practice_access_service, teacher_assignment_service
from app.services import mock_sitting_service as sit
from app.services.practice_access_service import resolve_viewer
from tests import test_learning
from tests import test_practice_tracker as tpt
from tests.test_files_and_paper_access_batch_a import _attach_on_paper, _handed_over, _written_world
from tests.test_learning import _make_school_admin, _make_student, _make_super_admin
from tests.test_mock_sittings import SMALL, _paper
from tests.test_practice_tracker import (
    _activity, _assign, _assign_teacher_section, _login, _make_school, _make_sectioned_student,
    _make_teacher, _question, _school_year, _submit_constructed, _target, _utc,
)

tpt._CH.update({f"MWT{i}": 310 + i for i in range(1, 11)})  # 311-320: unused elsewhere (14 Dec 2026)


@pytest.fixture
def pin_today(monkeypatch):
    monkeypatch.setattr(teacher_assignment_service, "today_in_india", lambda: tpt.PINNED_TODAY)
    return tpt.PINNED_TODAY


def _listed(db, school):
    from app.services import marking_gap_service as gap

    return {item["id"]: item for item in gap.unmarked_without_teacher(db, school.id)["items"]}


def _grade(client, headers, attempt, question, score=1):
    return client.post(f"/api/learning/tracker/attempts/{attempt.id}/grades",
                       json={"grades": [{"questionId": question.id, "score": score}]}, headers=headers)


def _level5(db):
    return db.query(ClassLevel).filter(ClassLevel.code == "5").first()


def _deactivate(db, teacher):
    """As the People screen does: the classes end today, the account stops."""
    teacher_assignment_service.end_assignments_for_teacher(
        db, teacher=teacher,
        assignment_ids={r.id for r in teacher_assignment_service.get_current_sections_for_teacher(db, teacher.id)},
    )
    teacher.is_active = False
    db.get(User, teacher.user_id).is_active = False
    db.commit()


# --- practice -----------------------------------------------------------------------------------


def test_a_section_with_no_teacher_is_listed_marked_by_the_admin_and_cleared_by_a_new_teacher(client, db_session, pin_today):
    db = db_session
    activity, chapter = _activity(db, "MWT1", constructed=True)
    school = _make_school(db, "mwt1")
    _school_year(db, school)
    teacher = _make_teacher(db, school, "mwt1-t")
    students = [_make_sectioned_student(db, school, f"mwt1-{i}", class_name="5", section="A") for i in range(2)]
    row = _assign_teacher_section(db, teacher, chapter.board_course_id, "A")
    practice = _assign(db, school, activity, teacher.user_id, created_at=_utc(2026, 11, 1))
    first, second = (_submit_constructed(db, "MWT1", practice, s) for s in students)
    teacher_assignment_service.end_assignment(db, assignment=row, end_date=pin_today)
    db.commit()

    admin = _make_school_admin(db, school, "mwt1")
    h = _login(client, admin.email)
    body = client.get("/api/marking/without-teacher", headers=h).json()
    assert body["canMark"] is True and body["school"]["id"] == school.id
    (item,) = body["items"]
    assert (item["kind"], item["id"], item["reason"]) == ("PRACTICE", practice.id, "NO_TEACHER")
    assert item["sectionLabel"].startswith("5A ")
    assert item["setBy"] == {"name": teacher.user.full_name, "kind": "TEACHER", "active": True}
    assert item["studentsWaiting"] == 2 and item["answersWaiting"] == 4
    assert [a["attemptId"] for a in item["attempts"]] == [first.id, second.id]

    # The admin marks one child's two answers from the page (the audited route).
    q2, q3 = _question(db, "MWT1-Q2"), _question(db, "MWT1-Q3")
    marked = client.post(f"/api/learning/tracker/attempts/{first.id}/grades",
                         json={"grades": [{"questionId": q2.id, "score": 2}, {"questionId": q3.id, "score": 1}]}, headers=h)
    assert marked.status_code == 200, marked.text
    audit = db.query(AuditLog).filter(AuditLog.event_type == "learning.attempt.manually_graded",
                                      AuditLog.user_id == admin.id).one()
    assert json.loads(audit.event_data_json)["attemptId"] == first.id
    (item,) = client.get("/api/marking/without-teacher", headers=h).json()["items"]
    assert item["studentsWaiting"] == 1 and item["answersWaiting"] == 2

    # A new teacher sees and marks this year's work, so it leaves the page.
    newcomer = _make_teacher(db, school, "mwt1-n")
    teacher_assignment_service.assign_teacher_to_section(
        db, school_id=school.id, teacher_id=newcomer.id, class_level_id=_level5(db).id, section="A",
        board_course_id=chapter.board_course_id, start_date=pin_today, admin_user_id=None)
    db.commit()
    assert client.get("/api/marking/without-teacher", headers=h).json()["items"] == []
    client.cookies.clear()
    hn = _login(client, newcomer.user.email)
    assert _grade(client, hn, second, q2).status_code == 200


def test_last_years_practice_is_listed_and_no_new_teacher_clears_it(client, db_session, pin_today):
    db = db_session
    activity, chapter = _activity(db, "MWT2", constructed=True)
    school = _make_school(db, "mwt2")
    _school_year(db, school)
    former = _make_teacher(db, school, "mwt2-f")
    newcomer = _make_teacher(db, school, "mwt2-n")
    student = _make_sectioned_student(db, school, "mwt2-a", class_name="5", section="A")
    teacher_assignment_service.assign_teacher_to_section(
        db, school_id=school.id, teacher_id=former.id, class_level_id=_level5(db).id, section="A",
        board_course_id=chapter.board_course_id, start_date=date(2025, 6, 1), admin_user_id=None)
    db.commit()
    row = db.query(TeacherSectionAssignment).filter_by(teacher_id=former.id, end_date=None).one()
    practice = _assign(db, school, activity, former.user_id, created_at=_utc(2026, 3, 10))
    _submit_constructed(db, "MWT2", practice, student)
    teacher_assignment_service.transfer_teacher(db, assignment=row, new_teacher_id=newcomer.id,
                                                transfer_date=date(2026, 4, 1), admin_user_id=None)
    db.commit()

    item = _listed(db, school)[practice.id]
    assert item["reason"] == "LAST_YEAR" and item["answersWaiting"] == 2
    # Another new teacher changes nothing: last year's work is no new teacher's.
    third = _make_teacher(db, school, "mwt2-3")
    teacher_assignment_service.transfer_teacher(
        db, assignment=db.query(TeacherSectionAssignment).filter_by(teacher_id=newcomer.id, end_date=None).one(),
        new_teacher_id=third.id, transfer_date=pin_today, admin_user_id=None)
    db.commit()
    assert _listed(db, school)[practice.id]["reason"] == "LAST_YEAR"


def test_a_teacher_who_keeps_the_class_marks_last_years_work_so_it_is_not_listed(db_session, pin_today):
    """(guard) The same teacher on the same class across years sees their past years."""
    db = db_session
    activity, chapter = _activity(db, "MWT3", constructed=True)
    school = _make_school(db, "mwt3")
    _school_year(db, school)
    keeper = _make_teacher(db, school, "mwt3-k")
    student = _make_sectioned_student(db, school, "mwt3-a", class_name="5", section="A")
    teacher_assignment_service.assign_teacher_to_section(
        db, school_id=school.id, teacher_id=keeper.id, class_level_id=_level5(db).id, section="A",
        board_course_id=chapter.board_course_id, start_date=date(2025, 6, 1), admin_user_id=None)
    db.commit()
    practice = _assign(db, school, activity, keeper.user_id, created_at=_utc(2026, 3, 10))
    _submit_constructed(db, "MWT3", practice, student)
    assert _listed(db, school) == {}


def test_a_mid_year_takeover_puts_earlier_work_on_the_page_on_1_april(db_session, monkeypatch):
    db = db_session
    monkeypatch.setattr(teacher_assignment_service, "today_in_india", lambda: date(2027, 3, 31))
    activity, chapter = _activity(db, "MWT4", constructed=True)
    school = _make_school(db, "mwt4")
    former = _make_teacher(db, school, "mwt4-f")
    newcomer = _make_teacher(db, school, "mwt4-n")
    student = _make_sectioned_student(db, school, "mwt4-a", class_name="5", section="A")
    row = _assign_teacher_section(db, former, chapter.board_course_id, "A")
    practice = _assign(db, school, activity, former.user_id, created_at=_utc(2026, 10, 5))
    _submit_constructed(db, "MWT4", practice, student)
    teacher_assignment_service.transfer_teacher(db, assignment=row, new_teacher_id=newcomer.id,
                                                transfer_date=date(2026, 11, 2), admin_user_id=None)
    db.commit()
    assert _listed(db, school) == {}                       # 31 Mar: the new teacher marks it
    monkeypatch.setattr(teacher_assignment_service, "today_in_india", lambda: date(2027, 4, 1))
    assert _listed(db, school)[practice.id]["reason"] == "LAST_YEAR"


def test_practice_for_chosen_students_is_listed_once_its_teacher_has_left(db_session, pin_today):
    db = db_session
    activity, chapter = _activity(db, "MWT5", constructed=True)
    school = _make_school(db, "mwt5")
    _school_year(db, school)
    teacher = _make_teacher(db, school, "mwt5-t")
    _assign_teacher_section(db, teacher, chapter.board_course_id, "A")
    student = _make_sectioned_student(db, school, "mwt5-a", class_name="5", section="A")
    chosen = test_learning.create_assignment_again(
        db, school=school, learning_activity=activity, assigned_by_user_id=teacher.user_id,
        student_ids=[student.id], reason="TEACHER_SELECTED")
    assert practice_access_service.assignment_scope(chosen) is None
    _submit_constructed(db, "MWT5", chosen, student)
    # (guard) Its maker is active, with or without a section: theirs to mark.
    teacher_assignment_service.end_assignment(
        db, assignment=db.query(TeacherSectionAssignment).filter_by(teacher_id=teacher.id, end_date=None).one(),
        end_date=pin_today)
    db.commit()
    assert _listed(db, school) == {}
    teacher.is_active = False
    db.get(User, teacher.user_id).is_active = False
    db.commit()
    item = _listed(db, school)[chosen.id]
    assert item["reason"] == "TEACHER_LEFT" and item["sectionKey"] is None
    assert item["setBy"] == {"name": teacher.user.full_name, "kind": "TEACHER", "active": False}


def test_a_holder_whose_account_is_inactive_counts_as_no_teacher(db_session, pin_today):
    """A teacher deactivated before #273 may still hold a class on paper."""
    db = db_session
    activity, chapter = _activity(db, "MWT6", constructed=True)
    school = _make_school(db, "mwt6")
    _school_year(db, school)
    teacher = _make_teacher(db, school, "mwt6-t")
    _assign_teacher_section(db, teacher, chapter.board_course_id, "A")
    student = _make_sectioned_student(db, school, "mwt6-a", class_name="5", section="A")
    practice = _assign(db, school, activity, teacher.user_id, created_at=_utc(2026, 11, 1))
    _submit_constructed(db, "MWT6", practice, student)
    assert _listed(db, school) == {}
    teacher.is_active = False
    db.commit()
    assert _listed(db, school)[practice.id]["reason"] == "NO_TEACHER"


def test_the_list_agrees_with_who_can_mark_for_every_teacher_of_the_school(client, db_session, pin_today):
    """Parity: a piece of practice is listed exactly when no active teacher of
    the school -- any of them, not only the section's -- gets 200 from the
    real marking route."""
    db = db_session
    activity, chapter = _activity(db, "MWT7", constructed=True)
    school = _make_school(db, "mwt7")
    _school_year(db, school)
    a_teacher = _make_teacher(db, school, "mwt7-a")
    b_teacher = _make_teacher(db, school, "mwt7-b")
    bystander = _make_teacher(db, school, "mwt7-x")
    _assign_teacher_section(db, bystander, chapter.board_course_id, "C")
    kid_a = _make_sectioned_student(db, school, "mwt7-ka", class_name="5", section="A")
    kid_b = _make_sectioned_student(db, school, "mwt7-kb", class_name="5", section="B")
    row_a = _assign_teacher_section(db, a_teacher, chapter.board_course_id, "A")
    _assign_teacher_section(db, b_teacher, chapter.board_course_id, "B")
    this_year_a = _assign(db, school, activity, a_teacher.user_id, section="A", created_at=_utc(2026, 11, 1))
    last_year_b = _assign(db, school, activity, b_teacher.user_id, section="B", created_at=_utc(2026, 3, 1))
    this_year_b = _assign(db, school, activity, b_teacher.user_id, section="B", created_at=_utc(2026, 11, 2))
    attempts = {
        this_year_a.id: _submit_constructed(db, "MWT7", this_year_a, kid_a),
        last_year_b.id: _submit_constructed(db, "MWT7", last_year_b, kid_b),
        this_year_b.id: _submit_constructed(db, "MWT7", this_year_b, kid_b),
    }
    teacher_assignment_service.end_assignment(db, assignment=row_a, end_date=pin_today)
    db.commit()

    listed = set(_listed(db, school))
    # B set last_year_b (1 Mar, before B's window and this year), so B marks it.
    assert listed == {this_year_a.id}
    q2 = _question(db, "MWT7-Q2")
    marked_by: dict[str, set] = {aid: set() for aid in attempts}
    for teacher in (a_teacher, b_teacher, bystander):
        client.cookies.clear()
        h = _login(client, teacher.user.email)
        for assignment_id, attempt in attempts.items():
            if _grade(client, h, attempt, q2, 0).status_code == 200:
                marked_by[assignment_id].add(teacher.id)
    for assignment_id in attempts:
        assert (assignment_id in listed) == (not marked_by[assignment_id]), (assignment_id, marked_by[assignment_id])


def test_a_mock_paper_is_listed_exactly_when_no_teacher_can_save_its_marks(db_session):
    """Parity for mock papers, through save_marks for every teacher of the school."""
    db = db_session
    w = _written_world(db, "MWP5")
    _year_around_today(db, w["school"], "TMWP5")
    paper, _ = _paper(db, w, SMALL)
    (student,) = w["students"]
    _attach_on_paper(db, paper, student, submit=True)
    admin = resolve_viewer(db, _make_school_admin(db, w["school"], "mwp5"))
    view = sit.marking(db, admin, paper.id)
    (answer_id,) = [a["answerId"] for g in view["questions"] for a in g["answers"]]
    teachers = [w["teacher"], w["other"]]

    def who_can_mark():
        out = set()
        for t in teachers:
            try:
                sit.save_marks(db, resolve_viewer(db, t.user), paper.id, [{"answerId": answer_id, "score": None}])
                out.add(t.id)
            except HTTPException:
                pass
            db.rollback()
        return out

    assert who_can_mark() == {w["teacher"].id} and paper.id not in _listed(db, w["school"])
    db.rollback()
    row = db.query(TeacherSectionAssignment).filter_by(teacher_id=w["teacher"].id, section="A", end_date=None).one()
    teacher_assignment_service.end_assignment(db, assignment=row, end_date=date.today())
    db.commit()
    assert who_can_mark() == set() and paper.id in _listed(db, w["school"])


def test_practice_an_admin_set_for_chosen_students_and_a_childs_own_practice(db_session, pin_today):
    db = db_session
    activity, chapter = _activity(db, "MWT9", constructed=True)
    school = _make_school(db, "mwt10")
    _school_year(db, school)
    admin = _make_school_admin(db, school, "mwt10")
    kid = _make_sectioned_student(db, school, "mwt10-a", class_name="5", section="A")
    by_admin = test_learning.create_assignment_again(
        db, school=school, learning_activity=activity, assigned_by_user_id=admin.id,
        student_ids=[kid.id], reason="TEACHER_SELECTED")
    _submit_constructed(db, "MWT9", by_admin, kid)
    item = _listed(db, school)[by_admin.id]
    assert item["reason"] == "SET_BY_ADMIN" and item["sectionKey"] is None
    assert item["setBy"] == {"name": admin.full_name, "kind": "ADMIN", "active": True}

    # A child's own practice in a class with no teacher: set by the student.
    own = test_learning.create_assignment_again(
        db, school=school, learning_activity=activity, assigned_by_user_id=kid.user_id,
        student_ids=[kid.id], reason="SELF_PRACTICE",
        section_scope=(_level5(db).id, "A", chapter.board_course_id))
    _submit_constructed(db, "MWT9", own, kid)
    item = _listed(db, school)[own.id]
    assert item["reason"] == "NO_TEACHER"
    assert item["setBy"] == {"name": None, "kind": "STUDENT", "active": True}


# --- mock papers ----------------------------------------------------------------------------------


def _year_around_today(db, school, label):
    db.add(AcademicYear(school_id=school.id, label=label, start_date=date.today() - timedelta(days=60),
                        end_date=date.today() + timedelta(days=300), is_current=True))
    db.commit()


def test_a_mock_paper_in_a_section_with_no_teacher_is_listed(db_session):
    db = db_session
    w = _written_world(db, "MWP1")
    _year_around_today(db, w["school"], "TMWP1")
    paper, _ = _paper(db, w, SMALL)
    (student,) = w["students"]
    _attach_on_paper(db, paper, student, submit=True)
    assert _listed(db, w["school"]) == {}                 # (guard) its teacher marks it
    row = db.query(TeacherSectionAssignment).filter_by(teacher_id=w["teacher"].id, section="A", end_date=None).one()
    teacher_assignment_service.end_assignment(db, assignment=row, end_date=date.today())
    db.commit()
    item = _listed(db, w["school"])[paper.id]
    assert (item["kind"], item["reason"], item["studentsWaiting"], item["answersWaiting"]) == ("MOCK_PAPER", "NO_TEACHER", 1, 1)


def test_last_years_mock_paper_is_listed(db_session):
    db = db_session
    h = _handed_over(db, "MWP2")
    school, earlier = h["school"], h["earlier"]
    _attach_on_paper(db, earlier, h["student"], submit=True)
    assert earlier.id not in _listed(db, school)          # this year: the new teacher marks it
    year = db.query(AcademicYear).filter_by(school_id=school.id, is_current=True).one()
    year.start_date = date.today() - timedelta(days=5)
    db.commit()
    assert _listed(db, school)[earlier.id]["reason"] == "LAST_YEAR"
    assert h["later"].id not in _listed(db, school)       # (guard) this year's paper is the new teacher's


def test_a_timed_out_sitting_nobody_opened_is_listed_and_counted(db_session):
    """NEW-P44-1: until someone opened the paper, the sitting stayed in
    progress and its written answer was in no count."""
    db = db_session
    w = _written_world(db, "MWP3")
    _year_around_today(db, w["school"], "TMWP3")
    paper, _ = _paper(db, w, SMALL)
    (student,) = w["students"]
    _attach_on_paper(db, paper, student, submit=False)
    sitting = db.query(MockPaperSitting).filter_by(paper_id=paper.id).one()
    sitting.deadline_at = datetime.now(UTC) - timedelta(days=1)
    db.commit()
    row = db.query(TeacherSectionAssignment).filter_by(teacher_id=w["teacher"].id, section="A", end_date=None).one()
    assert teacher_assignment_service.waiting_counts(db, row) == (0, 1)
    db.rollback()
    teacher_assignment_service.end_assignment(db, assignment=row, end_date=date.today())
    db.commit()
    assert _listed(db, w["school"])[paper.id]["answersWaiting"] == 1


def test_a_mock_marking_audit_keeps_each_answers_mark_before_and_after(client, db_session):
    """NEW-P44-2, for every marker; here the school's admin."""
    db = db_session
    w = _written_world(db, "MWP4")
    _year_around_today(db, w["school"], "TMWP4")
    paper, _ = _paper(db, w, SMALL)
    (student,) = w["students"]
    _attach_on_paper(db, paper, student, submit=True)
    admin = _make_school_admin(db, w["school"], "mwp4")
    view = sit.marking(db, resolve_viewer(db, admin), paper.id)
    (answer,) = [a for g in view["questions"] for a in g["answers"]]
    h = _login(client, admin.email)
    for score in (2, 3):
        response = client.post(f"/api/mock-papers/{paper.id}/marks",
                               json={"marks": [{"answerId": answer["answerId"], "score": score}]}, headers=h)
        assert response.status_code == 200, response.text
    rows = [json.loads(r.event_data_json) for r in db.query(AuditLog).filter(
        AuditLog.event_type == "mock_paper.marked", AuditLog.user_id == admin.id)]
    rows = [r for r in rows if r.get("paperId") == paper.id]
    changes = sorted((c for r in rows for c in r["changes"]), key=lambda c: c["score"])
    assert [(c["previousScore"], c["score"]) for c in changes] == [(None, 2), (2, 3)]
    for r in rows:
        (change,) = r["changes"]
        assert change["answerId"] == answer["answerId"] and change["studentId"] == student.id
        assert r["answers"] == 1


# --- who sees the page ----------------------------------------------------------------------------


def test_who_sees_the_page(client, db_session, pin_today):
    db = db_session
    school = _make_school(db, "mwt8")
    other = _make_school(db, "mwt8-o")
    teacher = _make_teacher(db, school, "mwt8-t")
    student = _make_student(db, school, "mwt8-s")
    admin = _make_school_admin(db, school, "mwt8")
    sup = _make_super_admin(db, "mwt8")

    h = _login(client, admin.email)
    assert client.get("/api/marking/without-teacher", headers=h).status_code == 200
    assert client.get(f"/api/marking/without-teacher?schoolId={other.id}", headers=h).status_code == 404
    client.cookies.clear()
    h = _login(client, sup.email)
    assert client.get("/api/marking/without-teacher", headers=h).status_code == 422
    body = client.get(f"/api/marking/without-teacher?schoolId={other.id}", headers=h).json()
    assert body["school"]["id"] == other.id and body["canMark"] is False
    assert client.get("/api/marking/without-teacher?schoolId=nope", headers=h).status_code == 404
    for who in (teacher.user, student.user):
        client.cookies.clear()
        h = _login(client, who.email)
        assert client.get("/api/marking/without-teacher", headers=h).status_code == 403


def test_the_change_dialog_counts_earlier_work_no_teacher_can_mark(client, db_session, pin_today):
    db = db_session
    activity, chapter = _activity(db, "MWT8", constructed=True)
    school = _make_school(db, "mwt9")
    _school_year(db, school)
    former = _make_teacher(db, school, "mwt9-f")
    newcomer = _make_teacher(db, school, "mwt9-n")
    student = _make_sectioned_student(db, school, "mwt9-a", class_name="5", section="A")
    teacher_assignment_service.assign_teacher_to_section(
        db, school_id=school.id, teacher_id=former.id, class_level_id=_level5(db).id, section="A",
        board_course_id=chapter.board_course_id, start_date=date(2025, 6, 1), admin_user_id=None)
    db.commit()
    row = db.query(TeacherSectionAssignment).filter_by(teacher_id=former.id, end_date=None).one()
    practice = _assign(db, school, activity, former.user_id, created_at=_utc(2026, 3, 10))
    _submit_constructed(db, "MWT8", practice, student)
    teacher_assignment_service.transfer_teacher(db, assignment=row, new_teacher_id=newcomer.id,
                                                transfer_date=date(2026, 4, 1), admin_user_id=None)
    db.commit()
    held = db.query(TeacherSectionAssignment).filter_by(teacher_id=newcomer.id, end_date=None).one()
    admin = _make_school_admin(db, school, "mwt9")
    h = _login(client, admin.email)
    (cls,) = client.get(f"/api/teacher-assignments/waiting?ids={held.id}", headers=h).json()["classes"]
    assert (cls["waitingPractice"], cls["waitingPapers"], cls["withoutTeacher"]) == (0, 0, 1)
    (section,) = teacher_assignment_service.open_sections_for_teacher(db, newcomer)
    assert section["withoutTeacher"] == 1


def test_a_teacher_who_kept_the_class_leaving_moves_last_years_work_to_the_page(client, db_session, pin_today):
    """Advisor REVIEW: the teacher who kept 5A since last year can mark its
    unmarked March work today, so it is not listed -- but the dialog must
    still say it, because after End no new teacher can mark it."""
    db = db_session
    activity, chapter = _activity(db, "MWT10", constructed=True)
    school = _make_school(db, "mwt11")
    _school_year(db, school)
    keeper = _make_teacher(db, school, "mwt11-k")
    kid = _make_sectioned_student(db, school, "mwt11-a", class_name="5", section="A")
    teacher_assignment_service.assign_teacher_to_section(
        db, school_id=school.id, teacher_id=keeper.id, class_level_id=_level5(db).id, section="A",
        board_course_id=chapter.board_course_id, start_date=date(2025, 6, 1), admin_user_id=None)
    db.commit()
    row = db.query(TeacherSectionAssignment).filter_by(teacher_id=keeper.id, end_date=None).one()
    practice = _assign(db, school, activity, keeper.user_id, created_at=_utc(2026, 3, 10))
    _submit_constructed(db, "MWT10", practice, kid)
    assert _listed(db, school) == {}

    admin = _make_school_admin(db, school, "mwt11")
    h = _login(client, admin.email)
    (cls,) = client.get(f"/api/teacher-assignments/waiting?ids={row.id}", headers=h).json()["classes"]
    assert (cls["waitingPractice"], cls["withoutTeacher"]) == (0, 1)
    (section,) = teacher_assignment_service.open_sections_for_teacher(db, keeper)
    assert section["withoutTeacher"] == 1
    teacher_assignment_service.end_assignment(db, assignment=row, end_date=pin_today)
    db.commit()
    assert _listed(db, school)[practice.id]["reason"] == "LAST_YEAR"
