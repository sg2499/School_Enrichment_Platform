"""Phase 4 Batch 2 (8 Dec 2026): correcting a person, and what a section move does.

A-039: a School Admin (own school) or the Super Admin corrects a teacher's or
student's name, and a student's class, section and roll number, through
PATCH /api/roster/people/{id}. The Super Admin may also correct a School
Admin's name. Each edit leaves an audit row on the admin's trail and one on
the person's own, neither holding a name.

P4-D5, a section move takes effect now:
  * practice from the old section the child has not started, still open by
    its due date in India, and set for the whole section, comes off;
  * open whole-section practice in the new section is added;
  * overdue, started and chosen-students practice is left as it is;
  * an old-section mock paper the child has not started, still upcoming or
    open, comes off; one they started stays.

P4-D6: a workbook student whose name matches a student in another section is
a warning the admin confirms row by row before the import goes ahead.

NEW-P3-5 / P4-D8: a code is changed only while the person has never signed
in, and the change issues a new first password, so the old slip is void.

The two import refusals raised mid-import (a section, or a code, email or
mobile taken meanwhile) now leave an audit row like the others.

NEW-R3S3-1: the Super Admin's school page says which admins are locked out.
"""

import json
import os
import threading
from datetime import date, datetime, timedelta, timezone

import pytest

from app.models import AuditLog, SignInFailure, Student, User
from app.models.curriculum import ClassLevel
from app.models.learning import Assignment, AssignmentTarget, Attempt
from app.models.papers import MockPaperSitting, MockPaperVersion
from app.models.teacher_assignment import TeacherSectionAssignment
from app.services import learning_service, school_setup_service as setup
from app.services.teacher_assignment_service import today_in_india
from tests.test_learning import (
    PASSWORD,
    _assign_teacher_section,
    _login,
    _make_school,
    _make_school_admin,
    _make_super_admin,
    _make_teacher,
    _published_single_activity,
)
from tests.test_school_setup import _post, _student_login, _world, _xlsx

# Chapter numbers of their own for the practice sets made here (test_learning._ac).
import tests.test_learning as _tl

for _n, _s in enumerate([f"ed5{i}" for i in range(7)] + ["ed8", "ed16", "ed17"] + [f"ed18{i}" for i in range(3)]
                     + ["ed190", "ed191", "ed200", "ed201"], start=271):
    _tl._CHAPTER_NUM[_s] = _n


def _kid(db, school, suffix, *, section="A", roll=None, class_code="5", name=None):
    """A student stored the way the setup workbook stores one: class as
    Krama's class code with its class level, section in capitals, a roll."""
    from app.core.security import hash_password

    level = db.query(ClassLevel).filter(ClassLevel.code == class_code).one()
    user = User(full_name=name or f"Child {suffix}", password_hash=hash_password(PASSWORD), role="STUDENT",
                must_change_password=True)
    db.add(user)
    db.flush()
    student = Student(user_id=user.id, school_id=school.id, student_code=f"STU-{suffix}", class_name=level.code,
                      class_level_id=level.id, section=section, roll_number=roll)
    db.add(student)
    db.commit()
    return student


def _admin(client, admin):
    return {**_login(client, admin.email), "x-auth-role": "ADMIN"}


def _patch(client, headers, user_id, **body):
    return client.patch(f"/api/roster/people/{user_id}", json=body, headers=headers)


class _Row:
    def __init__(self, row):
        self.details = json.loads(row.event_data_json or "{}")
        self.raw = row.event_data_json or ""


def _events(db, event, user_id=None):
    q = db.query(AuditLog).filter(AuditLog.event_type == event)
    if user_id:
        q = q.filter(AuditLog.user_id == user_id)
    return [_Row(r) for r in q.all()]


# --- A-039: who may correct whom, and what is checked ---------------------------------------


def test_a_school_admin_corrects_a_childs_name_section_and_roll(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "ED1")
    kid = _kid(db, school, "ed1-a", section="A", roll="3", name="Aarav Sharma")
    headers = _admin(client, admin)

    done = _patch(client, headers, kid.user_id, fullName="  Aarav   Sharmaa ", section="b", rollNumber="07")
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["person"]["fullName"] == "Aarav Sharmaa"
    assert (body["person"]["className"], body["person"]["section"], body["person"]["rollNumber"]) == ("5", "B", "07")
    assert body["moved"]["from"] == "5A" and body["moved"]["to"] == "5B"
    db.expire_all()
    stored = db.get(Student, kid.id)
    assert (stored.section, stored.roll_number, stored.user.full_name) == ("B", "07", "Aarav Sharmaa")

    [mine] = _events(db, "roster.person_edited", admin.id)
    assert set(mine.details["changed"]) == {"fullName", "section", "rollNumber"}
    assert mine.details["from"] == {"className": "5", "section": "A", "rollNumber": "3"}
    assert mine.details["to"] == {"className": "5", "section": "B", "rollNumber": "07"}
    [theirs] = _events(db, "account.details_changed_by_admin", kid.user_id)
    assert theirs.details["byRole"] == "ADMIN" and "fullName" in theirs.details["changed"]
    # A name is never written to either trail.
    for row in (mine, theirs):
        assert "Aarav" not in row.raw


def test_only_the_right_admin_may_correct_someone(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "ED2")
    other_school, _other_admin, _ = _world(db, "ED2X")
    stranger = _kid(db, other_school, "ed2-x")
    fellow = _make_school_admin(db, school, "ed2-fellow")
    teacher = _make_teacher(db, school, "ed2-t")
    headers = _admin(client, admin)

    assert _patch(client, headers, stranger.user_id, fullName="Someone").status_code == 404
    assert _patch(client, headers, fellow.id, fullName="Someone").status_code == 403
    teacher_said = _patch(client, headers, teacher.user_id, section="B")
    assert teacher_said.status_code == 422
    assert "Only a student has a class, section and roll number" in teacher_said.json()["detail"]["message"]
    assert _patch(client, headers, teacher.user_id, fullName="Teacher Corrected").status_code == 200

    # A teacher can't call the route at all.
    teacher_headers = {**_login(client, teacher.user.email), "x-auth-role": "TEACHER"}
    assert _patch(client, teacher_headers, stranger.user_id, fullName="X").status_code == 403

    # The Super Admin may correct a School Admin's name, and only the name.
    sa = _make_super_admin(db, "ed2-sa")
    sa_headers = {**_login(client, sa.email), "x-auth-role": "SUPER_ADMIN"}
    assert _patch(client, sa_headers, fellow.id, fullName="Fellow Admin").status_code == 200
    assert _patch(client, sa_headers, fellow.id, code="ABC-1").status_code == 422


def test_a_roll_number_already_used_in_the_section_is_refused_with_its_holder(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "ED3")
    _kid(db, school, "ed3-b", section="B", roll="7", name="Meera Iyer")
    moving = _kid(db, school, "ed3-a", section="A", roll="7")
    headers = _admin(client, admin)

    # A section change alone carries the roll number over, and it is taken there.
    refused = _patch(client, headers, moving.user_id, section="B")
    assert refused.status_code == 422
    assert refused.json()["detail"]["message"] == "Roll number 7 in 5B already belongs to Meera Iyer."
    # "07" and 7 are the same roll number, as on the workbook.
    assert _patch(client, headers, moving.user_id, section="B", rollNumber="07").status_code == 422
    assert _patch(client, headers, moving.user_id, section="B", rollNumber="8").status_code == 200


def test_values_are_checked_as_the_workbook_checks_them(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "ED4")
    kid = _kid(db, school, "ed4-a")
    headers = _admin(client, admin)

    def said(**body):
        response = _patch(client, headers, kid.user_id, **body)
        assert response.status_code == 422, response.text
        return response.json()["detail"]["message"]

    assert said(fullName="   ") == "Enter the person's full name."
    assert said(fullName="A" * 151) == "Keep the name to 150 characters."
    assert "isn't a class Krama has" in said(className="13")
    assert "isn't a section" in said(section="5")
    assert "Roll Number can have letters, digits, / and - only" in said(rollNumber="7 a")


# --- P4-D5: open work on a section move -----------------------------------------------------


def _set(db, school, activity, section, *, students=None, due=None, class_code="5"):
    assignment = learning_service.create_assignment(
        db, school=school, learning_activity=activity, assigned_by_user_id=_assigner_id(db, school),
        class_name=class_code, section=section, student_ids=students, due_date=due, reason="TEACHER_SELECTED",
        section_scope=None,
    )
    if students:  # chosen students of one section are recorded as that section's (#161)
        level = db.query(ClassLevel).filter(ClassLevel.code == class_code).one()
        assignment.class_level_id, assignment.section = level.id, section
        db.commit()
    return assignment


def _assigner_id(db, school):
    from tests.test_learning import _assigner

    return _assigner(db, school)


def _targeted(db, assignment, student):
    return db.query(AssignmentTarget).filter_by(assignment_id=assignment.id, student_id=student.id).first()


def test_a_move_takes_open_whole_section_practice_with_it_and_leaves_the_rest(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "ED5")
    child = _kid(db, school, "ed5-child", section="A")
    stay_a = _kid(db, school, "ed5-a2", section="A")
    in_b = _kid(db, school, "ed5-b1", section="B")
    _kid(db, school, "ed5-b2", section="B")  # left out of the set chosen for in_b
    today = today_in_india()
    soon, past = (today + timedelta(days=5)).isoformat(), (today - timedelta(days=2)).isoformat()

    acts = [_published_single_activity(db, f"ed5{i}") for i in range(7)]
    open_a = _set(db, school, acts[0], "A", due=soon)
    overdue_a = _set(db, school, acts[1], "A", due=past)
    started_a = _set(db, school, acts[2], "A", due=soon)
    chosen_a = _set(db, school, acts[3], "A", students=[child.id], due=soon)
    open_b = _set(db, school, acts[4], "B", due=soon)
    overdue_b = _set(db, school, acts[5], "B", due=past)
    chosen_b = _set(db, school, acts[6], "B", students=[in_b.id], due=None)
    started_target = _targeted(db, started_a, child)
    learning_service.start_attempt(db, child, started_target.id)

    done = _patch(client, _admin(client, admin), child.user_id, section="B")
    assert done.status_code == 200, done.text
    assert done.json()["moved"] == {
        "from": "5A", "to": "5B", "practiceRemoved": 1, "practiceAdded": 1, "papersRemoved": 0,
    }
    db.expire_all()
    assert _targeted(db, open_a, child) is None  # unstarted and open: off their list
    assert _targeted(db, open_a, stay_a) is not None  # nobody else's copy is touched
    assert _targeted(db, overdue_a, child) is not None  # already counted as missed: stays
    assert _targeted(db, started_a, child) is not None  # started work stays
    assert db.query(Attempt).filter(Attempt.assignment_target_id == started_target.id).count() == 1
    assert _targeted(db, chosen_a, child) is not None  # set for chosen children: not ours to move
    assert _targeted(db, open_b, child) is not None  # the new section's open practice is theirs now
    assert _targeted(db, overdue_b, child) is None
    assert _targeted(db, chosen_b, child) is None
    [row] = _events(db, "roster.person_edited", admin.id)
    assert (row.details["practiceRemoved"], row.details["practiceAdded"]) == (1, 1)

    # The student's own list: the new set, not the old one.
    kid_headers = {**_login_code(client, child), "x-auth-role": "STUDENT"}
    listed = {a["assignmentId"] for a in client.get("/api/learning/assignments", headers=kid_headers).json()["assignments"]}
    assert open_b.id in listed and open_a.id not in listed


def test_a_deactivated_child_moved_on_paper_is_given_no_new_practice(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "ED16")
    child = _kid(db, school, "ed16-child", section="A")
    child.is_active = False
    _kid(db, school, "ed16-b1", section="B")
    db.commit()
    due = (today_in_india() + timedelta(days=4)).isoformat()
    open_b = _set(db, school, _published_single_activity(db, "ed16"), "B", due=due)
    done = _patch(client, _admin(client, admin), child.user_id, section="B")
    assert done.status_code == 200, done.text
    assert done.json()["moved"]["practiceAdded"] == 0
    assert _targeted(db, open_b, child) is None


def test_practice_set_for_both_sections_is_never_given_twice(client, db_session):
    """The same practice can be set for 5A and for 5B. A child who started it
    in 5A, or missed it there (counted as 0), is not handed 5B's copy too.
    One they never started in 5A comes off, and 5B's copy takes its place."""
    db = db_session
    school, admin, _course = _world(db, "ED18")
    child = _kid(db, school, "ed18-child", section="A")
    _kid(db, school, "ed18-a2", section="A")
    _kid(db, school, "ed18-b1", section="B")
    today = today_in_india()
    soon, past = (today + timedelta(days=5)).isoformat(), (today - timedelta(days=2)).isoformat()
    started, missed, fresh = (_published_single_activity(db, f"ed18{i}") for i in range(3))
    started_a = _set(db, school, started, "A", due=soon)
    learning_service.start_attempt(db, child, _targeted(db, started_a, child).id)
    started_b = _set(db, school, started, "B", due=soon)
    _set(db, school, missed, "A", due=past)
    missed_b = _set(db, school, missed, "B", due=soon)
    fresh_a = _set(db, school, fresh, "A", due=soon)
    fresh_b = _set(db, school, fresh, "B", due=soon)

    done = _patch(client, _admin(client, admin), child.user_id, section="B")
    assert done.status_code == 200, done.text
    assert (done.json()["moved"]["practiceRemoved"], done.json()["moved"]["practiceAdded"]) == (1, 1)
    db.expire_all()
    assert _targeted(db, started_b, child) is None
    assert _targeted(db, missed_b, child) is None
    assert _targeted(db, fresh_a, child) is None and _targeted(db, fresh_b, child) is not None


def test_practice_with_no_due_date_leaves_with_the_child_and_is_not_handed_on(client, db_session):
    """No due date means the set never closes. Unstarted, it comes off the
    child's old list; the new section's are not handed to a child who
    arrives later (months of them could be waiting)."""
    db = db_session
    school, admin, _course = _world(db, "ED19")
    child = _kid(db, school, "ed19-child", section="A")
    _kid(db, school, "ed19-a2", section="A")
    _kid(db, school, "ed19-b1", section="B")
    undated_a = _set(db, school, _published_single_activity(db, "ed190"), "A", due=None)
    undated_b = _set(db, school, _published_single_activity(db, "ed191"), "B", due=None)

    done = _patch(client, _admin(client, admin), child.user_id, section="B")
    assert done.status_code == 200, done.text
    assert (done.json()["moved"]["practiceRemoved"], done.json()["moved"]["practiceAdded"]) == (1, 0)
    db.expire_all()
    assert _targeted(db, undated_a, child) is None and _targeted(db, undated_b, child) is None


def test_a_class_change_is_a_correction_that_moves_the_childs_work_too(client, db_session):
    """P4-D7: Class 5 to Class 6 through Edit, as a correction."""
    db = db_session
    school, admin, _course = _world(db, "ED20")
    six = db.query(ClassLevel).filter(ClassLevel.code == "6").first()
    if six is None:
        five = db.query(ClassLevel).filter(ClassLevel.code == "5").one()
        six = ClassLevel(code="6", display_name="Class 6", display_order=(five.display_order or 5) + 1)
        db.add(six)
        db.commit()
    child = _kid(db, school, "ed20-child", section="A", roll="2")
    _kid(db, school, "ed20-5a", section="A")
    _kid(db, school, "ed20-6a", section="A", class_code="6")
    soon = (today_in_india() + timedelta(days=5)).isoformat()
    five_a = _set(db, school, _published_single_activity(db, "ed200"), "A", due=soon)
    six_a = _set(db, school, _published_single_activity(db, "ed201"), "A", due=soon, class_code="6")

    done = _patch(client, _admin(client, admin), child.user_id, className="6", section="A")
    assert done.status_code == 200, done.text
    assert done.json()["moved"] == {"from": "5A", "to": "6A", "practiceRemoved": 1, "practiceAdded": 1, "papersRemoved": 0}
    db.expire_all()
    stored = db.get(Student, child.id)
    assert (stored.class_name, stored.class_level_id, stored.section, stored.roll_number) == ("6", six.id, "A", "2")
    assert _targeted(db, five_a, child) is None and _targeted(db, six_a, child) is not None
    [row] = _events(db, "roster.person_edited", admin.id)
    assert set(row.details["changed"]) == {"className"}
    assert row.details["from"]["className"] == "5" and row.details["to"]["className"] == "6"


def _login_code(client, student):
    """Signs a student in by code with the fixture password, leaving the
    must-change-password flag in place does not matter for the list route
    in these tests: the fixture user is made without it."""
    user = student.user
    user.must_change_password = False
    from sqlalchemy.orm import object_session

    object_session(student).commit()
    response = client.post(
        "/api/auth/login", json={"identifier": student.student_code, "password": PASSWORD, "signInAs": "STUDENT"}
    )
    assert response.status_code == 200, response.text
    return {"x-csrf-token": client.cookies.get("se_csrf")}


def test_after_a_move_the_old_teacher_no_longer_lists_the_child_and_the_new_one_does(client, db_session):
    db = db_session
    school, admin, course = _world(db, "ED6")
    child = _kid(db, school, "ed6-child", section="A")
    teacher_a = _make_teacher(db, school, "ed6-ta")
    teacher_b = _make_teacher(db, school, "ed6-tb")
    _assign_teacher_section(db, teacher_a, course.id, "A")
    _assign_teacher_section(db, teacher_b, course.id, "B")
    assert _patch(client, _admin(client, admin), child.user_id, section="B").status_code == 200

    def listed(teacher, section):
        headers = {**_login(client, teacher.user.email), "x-auth-role": "TEACHER"}
        got = client.get("/api/learning/section-students", params={"className": "5", "section": section}, headers=headers)
        assert got.status_code == 200, got.text
        return {s["id"] for s in got.json()["students"]}

    assert child.id not in listed(teacher_a, "A")
    assert child.id in listed(teacher_b, "B")


def test_a_move_takes_an_unstarted_upcoming_mock_paper_off_and_keeps_a_started_one(client, db_session):
    from app.services import mock_sitting_service as sit
    from tests.test_mock_papers import _world as mock_world
    from tests.test_mock_sittings import SMALL, T1, _paper
    from tests.test_school_setup import _make_school_admin as make_admin

    db = db_session
    w = mock_world(db, "ED7")
    child, other = w["students"][0], w["students"][1]
    level = db.query(ClassLevel).filter(ClassLevel.code == "5").one()
    for s in w["students"]:
        s.class_level_id = level.id
    db.commit()
    upcoming, _viewer = _paper(db, w, SMALL)
    started, _viewer = _paper(db, w, SMALL)
    sit.start(db, child, started.id, now=T1)

    admin = make_admin(db, w["school"], "ed7")
    done = _patch(client, _admin(client, admin), child.user_id, section="B")
    assert done.status_code == 200, done.text
    assert done.json()["moved"]["papersRemoved"] == 1
    db.expire_all()
    assert db.query(MockPaperVersion).filter_by(paper_id=upcoming.id, student_id=child.id).first() is None
    assert db.query(MockPaperVersion).filter_by(paper_id=upcoming.id, student_id=other.id).first() is not None
    assert db.query(MockPaperVersion).filter_by(paper_id=started.id, student_id=child.id).first() is not None
    assert db.query(MockPaperSitting).filter_by(paper_id=started.id, student_id=child.id).count() == 1
    papers = {p["id"] for p in sit.student_papers(db, db.get(Student, child.id))}
    assert upcoming.id not in papers and started.id in papers


@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="row locks need Postgres",
)
def test_a_move_never_deletes_practice_a_child_is_starting_at_that_moment(client, db_session):
    """The child presses Start while the admin saves the move: the attempt
    is being written (it holds the practice row) when the move reads it.
    The move waits, then sees the attempt, and leaves the practice alone."""
    from tests.conftest import TestingSessionLocal

    db = db_session
    school, admin, _course = _world(db, "ED8")
    child = _kid(db, school, "ed8-child", section="A")
    _kid(db, school, "ed8-other", section="A")
    activity = _published_single_activity(db, "ed8")
    due = (today_in_india() + timedelta(days=3)).isoformat()
    assignment = _set(db, school, activity, "A", due=due)
    target_id = _targeted(db, assignment, child).id
    headers = _admin(client, admin)

    starting = TestingSessionLocal()
    starting.add(Attempt(assignment_target_id=target_id, attempt_number=1, status="IN_PROGRESS"))
    starting.flush()  # the attempt's row is written and holds the practice row; not committed yet
    result = {}

    def move():
        result["response"] = _patch(client, headers, child.user_id, section="B")

    mover = threading.Thread(target=move)
    mover.start()
    mover.join(timeout=2)
    assert mover.is_alive(), "the move should wait for the attempt being written"
    starting.commit()
    starting.close()
    mover.join(timeout=20)
    assert result["response"].status_code == 200, result["response"].text
    db.expire_all()
    assert db.get(AssignmentTarget, target_id) is not None
    assert db.query(Attempt).filter(Attempt.assignment_target_id == target_id).count() == 1


@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="needs a second connection",
)
def test_a_child_starting_practice_that_just_came_off_their_list_is_told_in_words(db_session, monkeypatch):
    """The other order: the move removed the practice after the child's page
    read it, before their Start was written. The child gets a sentence, not
    "Something went wrong"."""
    from fastapi import HTTPException

    from tests.conftest import TestingSessionLocal

    db = db_session
    school, _admin_user, _course = _world(db, "ED17")
    child = _kid(db, school, "ed17-child", section="A")
    _kid(db, school, "ed17-other", section="A")
    due = (today_in_india() + timedelta(days=3)).isoformat()
    target_id = _targeted(db, _set(db, school, _published_single_activity(db, "ed17"), "A", due=due), child).id

    def removed_meanwhile(_db, _activity_id):
        other = TestingSessionLocal()
        other.query(AssignmentTarget).filter_by(id=target_id).delete()
        other.commit()
        other.close()
        return False

    monkeypatch.setattr(learning_service, "set_is_held", removed_meanwhile)
    with pytest.raises(HTTPException) as refused:
        learning_service.start_attempt(db, db.get(Student, child.id), target_id)
    assert refused.value.status_code == 404
    assert refused.value.detail["message"] == "This practice is no longer on your list."


# --- P4-D6: the same name in another section at import --------------------------------------


def test_the_import_asks_before_adding_a_child_whose_name_is_in_another_section(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "ED9")
    _kid(db, school, "ed9-asha", section="A", roll="4", name="Asha Rao")
    headers = _admin(client, admin)
    data = _xlsx([], [("Asha Rao", 5, "B", 1), ("Ravi Kumar", 5, "B", 2)])

    checked = _post(client, headers, "setup/check", data)
    assert checked.status_code == 200, checked.text
    body = checked.json()
    assert body["ok"] and body["newStudents"] == 2
    [warning] = body["warnings"]
    assert warning["sheet"] == "Students" and warning["row"] == 2
    assert "Asha Rao is already on Krama in 5A, roll number 4" in warning["message"]
    assert "use Edit under Teachers & Students" in warning["message"]

    refused = _post(client, headers, "setup/import", data)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "SETUP_NEEDS_CONFIRM"
    assert db.query(Student).filter(Student.school_id == school.id).count() == 1
    assert any(e.details.get("reason") == "unconfirmed" for e in _events(db, "roster.school_setup_import_refused", admin.id))

    # A tick for rows the admin was not shown doesn't count.
    wrong = client.post("/api/roster/setup/import", headers=headers, data={"confirmRows": "3"},
                        files={"file": ("setup.xlsx", data, "application/octet-stream")})
    assert wrong.status_code == 409

    confirmed = client.post("/api/roster/setup/import", headers=headers, data={"confirmRows": "2"},
                            files={"file": ("setup.xlsx", data, "application/octet-stream")})
    assert confirmed.status_code == 200, confirmed.text
    assert db.query(Student).filter(Student.school_id == school.id).count() == 3


# --- NEW-P3-5: a code changes only before first sign-in -------------------------------------


def test_a_code_is_changed_before_first_sign_in_and_the_old_slip_stops_working(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "ED10")
    kid = _kid(db, school, "ed10-a")
    prefix = school.code_prefix or _ensure_prefix(db, school)
    new_code = f"{prefix}-0412"
    headers = _admin(client, admin)

    done = _patch(client, headers, kid.user_id, code=new_code.lower())
    assert done.status_code == 200, done.text
    assert done.headers["cache-control"] == "no-store"
    sign_in = done.json()["signIn"]
    assert sign_in["signInWith"] == new_code and len(sign_in["temporaryPassword"]) == 12
    db.expire_all()
    assert db.get(Student, kid.id).student_code == new_code
    assert _student_login(f"STU-ed10-a", PASSWORD) == 401  # the old slip: neither half works
    assert _student_login(new_code, PASSWORD) == 401
    assert _student_login(new_code, sign_in["temporaryPassword"]) == 200
    [row] = _events(db, "roster.person_edited", admin.id)
    assert row.details["from"]["code"] == "STU-ed10-a" and row.details["to"]["code"] == new_code

    # The same code again is no change at all.
    again = _patch(client, headers, kid.user_id, code=new_code)
    assert again.status_code == 200 and again.json()["signIn"] is None


def _ensure_prefix(db, school):
    from app.services import code_prefix

    prefix = code_prefix.ensure_prefix(db, school)
    db.commit()
    return prefix


def test_a_code_is_not_changed_once_the_person_has_signed_in(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "ED11")
    prefix = _ensure_prefix(db, school)
    signed = _kid(db, school, "ed11-a")
    signed.user.last_active_at = datetime.now(timezone.utc)
    reset_later = _kid(db, school, "ed11-b")
    reset_later.user.last_active_at = datetime.now(timezone.utc) - timedelta(days=3)
    reset_later.user.must_change_password = True  # a reset raises it again
    with_session = _kid(db, school, "ed11-c")
    from app.models import UserSession

    db.add(UserSession(user_id=with_session.user_id, ip_address="127.0.0.1", user_agent="test"))
    db.commit()
    headers = _admin(client, admin)

    for i, person in enumerate((signed, reset_later, with_session)):
        refused = _patch(client, headers, person.user_id, code=f"{prefix}-90{i}")
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["message"] == (
            "This person has already signed in, so their code can't be changed. They keep the code they sign in with."
        )


def test_a_code_someone_has_is_refused(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "ED12")
    prefix = _ensure_prefix(db, school)
    holder = _kid(db, school, "ed12-holder", name="Kabir Khan")
    holder.student_code = f"{prefix}-0001"
    kid = _kid(db, school, "ed12-a")
    teacher = _make_teacher(db, school, "ed12-t")
    teacher.user.must_change_password = True
    db.commit()
    headers = _admin(client, admin)

    taken = _patch(client, headers, kid.user_id, code=f"{prefix}-0001")
    assert taken.status_code == 422
    assert taken.json()["detail"]["message"] == f"The code {prefix}-0001 already belongs to Kabir Khan at this school."
    wrong_prefix = _patch(client, headers, kid.user_id, code="ZZQ-0001")
    assert wrong_prefix.status_code == 422 and f"Codes at this school begin {prefix}-" in wrong_prefix.json()["detail"]["message"]
    # A teacher's code follows the same rules.
    assert _patch(client, headers, teacher.user_id, code=f"{prefix}-0001").status_code == 422
    assert _patch(client, headers, teacher.user_id, code=f"{prefix}-T01").status_code == 200


# --- the two import refusals raised mid-import ----------------------------------------------


@pytest.mark.parametrize(
    "raised, code, reason",
    [(setup.SectionTaken("5A Mathematics"), "SECTION_ALREADY_ASSIGNED", "sectionTaken"),
     (setup.PersonClash(), "SETUP_PERSON_CLASH", "personClash")],
)
def test_an_import_refused_mid_way_leaves_an_audit_row(client, db_session, monkeypatch, raised, code, reason):
    db = db_session
    school, admin, _course = _world(db, f"ED13{reason[:3]}")
    headers = _admin(client, admin)

    def refuse(*_args, **_kwargs):
        raise raised

    monkeypatch.setattr(setup, "apply_plan", refuse)
    response = _post(client, headers, "setup/import", _xlsx([], [("Nisha Gupta", 5, "A", 1)]))
    assert response.status_code == 409 and response.json()["detail"]["code"] == code
    rows = [e for e in _events(db, "roster.school_setup_import_refused", admin.id) if e.details.get("reason") == reason]
    assert len(rows) == 1 and rows[0].details["schoolId"] == school.id


# --- People and the school page carry what the screens need ---------------------------------


def test_people_lists_roll_numbers_and_who_has_never_signed_in(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "ED14")
    fresh = _kid(db, school, "ed14-a", roll="5")
    seen = _kid(db, school, "ed14-b")
    seen.user.last_active_at = datetime.now(timezone.utc)
    db.commit()
    people = client.get("/api/roster/people", headers=_admin(client, admin)).json()["people"]
    by_id = {p["id"]: p for p in people}
    assert by_id[fresh.user_id]["rollNumber"] == "5" and by_id[fresh.user_id]["neverSignedIn"] is True
    assert by_id[seen.user_id]["neverSignedIn"] is False


def test_the_super_admins_school_page_says_which_admins_are_locked(client, db_session):
    db = db_session
    school = _make_school(db, "ed15")
    locked = _make_school_admin(db, school, "ed15-locked")
    address = _make_school_admin(db, school, "ed15-address")
    free = _make_school_admin(db, school, "ed15-free")
    locked.locked_until = datetime.now(timezone.utc) + timedelta(minutes=10)
    db.add(SignInFailure(user_id=address.id, address_key="10.0.0.9", failed_count=5,
                         locked_until=datetime.now(timezone.utc) + timedelta(minutes=10)))
    db.commit()
    sa = _make_super_admin(db, "ed15-sa")
    headers = {**_login(client, sa.email), "x-auth-role": "SUPER_ADMIN"}
    detail = client.get(f"/api/schools-admin/{school.id}", headers=headers)
    assert detail.status_code == 200, detail.text
    states = {a["id"]: a["isLocked"] for a in detail.json()["admins"]}
    assert states == {locked.id: True, address.id: True, free.id: False}


def test_a_correction_on_the_persons_own_trail_is_filed_under_sign_in_and_accounts(client, db_session):
    """Seen live on 8 Dec: the person's own row read as "Other" in Activity."""
    db = db_session
    school, admin, _course = _world(db, "ED21")
    kid = _kid(db, school, "ed21-a")
    assert _patch(client, _admin(client, admin), kid.user_id, fullName="Child Corrected").status_code == 200
    sa = _make_super_admin(db, "ed21-sa")
    headers = {**_login(client, sa.email), "x-auth-role": "SUPER_ADMIN"}
    shown = client.get("/api/overview/activity", params={"category": "Sign-In and Accounts"}, headers=headers)
    assert shown.status_code == 200, shown.text
    events = shown.json().get("events") or shown.json().get("items") or []
    mine = [e for e in events if e["event"] == "Details Corrected by an Admin"]
    assert mine and all(e["group"] == "Sign-In and Accounts" for e in mine)


def test_a_refused_code_in_edit_says_what_to_do_in_the_dialog(client, db_session):
    """Seen live (NEW-P4B2-8): the workbook's "Leave Code blank for Krama to
    make one" was shown in Edit, where a blank code is refused."""
    db = db_session
    school, admin, _course = _world(db, "ED22")
    prefix = _ensure_prefix(db, school)
    kid = _kid(db, school, "ed22-a")
    headers = _admin(client, admin)
    wrong = _patch(client, headers, kid.user_id, code="ZZQ-0001").json()["detail"]["message"]
    assert wrong == f"Codes at this school begin {prefix}-, like {prefix}-0412. Keep their current code, or type one that begins {prefix}-."
    made = _patch(client, headers, kid.user_id, code="STU-ZZ-0001").json()["detail"]["message"]
    assert made == f"Codes beginning STU- or TCH- are made by Krama. Keep their current code, or type one that begins {prefix}-."
    for message in (wrong, made):
        assert "Leave Code blank" not in message
