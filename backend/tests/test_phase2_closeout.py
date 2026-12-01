"""Phase 2 close-out (1 Dec 2026).

- remove_unused_people.py --even-if-used on a test school whose teacher set practice
  (or whose student started self-practice) used to stop on a foreign key
  (assignments.assigned_by_user_id has no ON DELETE) with a raw traceback. It now
  lets those links go in the same transaction, removes the people, and lists the
  classes and sections that still have practice set.
- The operator scripts' printed hints carry no <placeholder>: copied into
  PowerShell, a "<" is a parse error.
"""
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from app.models import (
    Assignment,
    AssignmentTarget,
    Attempt,
    AttemptAnswer,
    Chapter,
    Evaluation,
    LearningActivity,
    Question,
    Student,
    Teacher,
    User,
)
from app.services import learning_service
from tests import test_learning
from tests.test_learning import _make_sectioned_student, _make_teacher, create_assignment_again
from tests.test_test_school_mark_251 import _activity, _people_school, _run, _section_school, db  # noqa: F401

test_learning._CHAPTER_NUM.setdefault("T26A", 43)
test_learning._CHAPTER_NUM.setdefault("T26H", 44)


def test_even_if_used_removes_a_teacher_who_set_practice(db, monkeypatch, capsys):  # noqa: F811
    if db.bind.dialect.name == "sqlite":
        pytest.skip("SQLite enforces no foreign keys; this runs on Postgres (TEST_DATABASE_URL)")
    activity = _activity(db, "T26A")
    school, sa = _people_school(db, "T26A-school", marked=True)
    student = db.query(Student).filter(Student.school_id == school.id).one()
    teacher = db.query(Teacher).filter(Teacher.school_id == school.id).one()
    db.get(User, teacher.user_id).last_active_at = datetime.now(timezone.utc)
    # Every link to a person's account that has no ON DELETE:
    activity.created_by = teacher.user_id
    chapter = db.get(Chapter, activity.chapter_id)
    chapter.created_by = teacher.user_id
    chapter.updated_by = student.user_id
    set_by_teacher = learning_service.create_assignment(
        db, school=school, learning_activity=activity, assigned_by_user_id=teacher.user_id, class_name="5", section="A"
    )
    # Self-practice is assigned by the child's own account, scoped to the
    # child's section (progress_service.start_self_practice).
    self_practice = create_assignment_again(
        db,
        school=school,
        learning_activity=activity,
        assigned_by_user_id=student.user_id,
        class_name="5",
        student_ids=[student.id],
        reason="SELF_PRACTICE",
        section_scope=(set_by_teacher.class_level_id, "A", set_by_teacher.board_course_id),
    )
    # An admin's pick of students: no section at all.
    picked = create_assignment_again(
        db, school=school, learning_activity=activity, assigned_by_user_id=None, class_name="5", student_ids=[student.id]
    )
    db.commit()
    assert picked.section is None and self_practice.section == "A"
    target = (
        db.query(AssignmentTarget)
        .filter(AssignmentTarget.assignment_id == set_by_teacher.id, AssignmentTarget.student_id == student.id)
        .one()
    )
    attempt = learning_service.start_attempt(db, student, target.id)
    q = db.query(Question).filter(Question.code == "T26A-P01-01").one()
    learning_service.save_answer(db, student, attempt.id, q.id, "A")
    learning_service.submit_attempt(db, student, attempt.id)
    db.commit()
    ids = {
        "teacher": teacher.id, "student": student.id, "t_user": teacher.user_id, "s_user": student.user_id,
        "a1": set_by_teacher.id, "a2": self_practice.id, "a3": picked.id, "attempt": attempt.id,
        "activity": activity.id, "chapter": chapter.id,
    }

    args = ["--school", school.name, "--even-if-used", "--by", sa.email, "--apply"]
    assert _run("remove_unused_people", args, monkeypatch) == 0
    out = capsys.readouterr().out
    assert "Done: removed 1 teachers and 1 students." in out
    assert "Practice is still set" in out
    assert "class 5, section A: 2 set" in out and "class 5, section -: 1 set" in out
    db.expire_all()
    assert db.query(User).filter(User.id.in_([ids["t_user"], ids["s_user"]])).count() == 0
    assert db.query(Teacher).filter(Teacher.id == ids["teacher"]).count() == 0
    assert db.query(Student).filter(Student.id == ids["student"]).count() == 0
    assert db.query(Attempt).filter(Attempt.id == ids["attempt"]).count() == 0
    assert db.query(AttemptAnswer).filter(AttemptAnswer.attempt_id == ids["attempt"]).count() == 0
    assert db.query(Evaluation).filter(Evaluation.attempt_id == ids["attempt"]).count() == 0
    # The assignments, the set and the chapter stay; they no longer name who made them.
    for aid in (ids["a1"], ids["a2"]):
        assert db.get(Assignment, aid).assigned_by_user_id is None
    assert db.get(LearningActivity, ids["activity"]).created_by is None
    ch = db.get(Chapter, ids["chapter"])
    assert ch.created_by is None and ch.updated_by is None

    # Every row the hint lists can be removed by the script it names.
    for section, gone in (("-", [ids["a3"]]), ("A", [ids["a1"], ids["a2"]])):
        args = ["--school", school.name, "--class-name", "5", "--section", section, "--by", sa.email, "--apply"]
        assert _run("remove_test_assignments", args, monkeypatch) == 0
        assert db.query(Assignment).filter(Assignment.id.in_(gone)).count() == 0
    assert db.query(Assignment).filter(Assignment.school_id == school.id).count() == 0


def test_a_refused_removal_prints_a_sentence_not_a_traceback(db, monkeypatch, capsys):  # noqa: F811
    """Whatever the database refuses, nothing is written and the operator reads
    one line."""
    from sqlalchemy.exc import IntegrityError

    import scripts.remove_unused_people as rup

    school, sa = _people_school(db, "T26B-school", marked=True)

    def _refuse(*_a, **_k):
        raise IntegrityError("DELETE FROM users", {}, Exception("update or delete on table \"users\" violates a key"))

    monkeypatch.setattr(rup, "remove_people", _refuse)
    assert _run("remove_unused_people", ["--school", school.name, "--by", sa.email, "--apply"], monkeypatch) == 1
    out = capsys.readouterr().out
    assert out.strip().splitlines()[-1].startswith("Nothing was removed: the database refused the change")
    assert db.query(Student).filter(Student.school_id == school.id).count() == 1


def test_operator_hints_carry_no_angle_brackets(db, monkeypatch, capsys):  # noqa: F811
    school, _sa = _people_school(db, "T26H-people", marked=True)
    s2, _sa2, _seven, _six = _section_school(db, "T26H", marked=True)
    runs = [
        ("mark_test_school", []),
        ("mark_test_school", ["--school", school.name, "--unmark"]),
        ("remove_unused_people", ["--school", school.name]),
        ("remove_test_assignments", ["--school", s2.name, "--class-name", "7", "--section", "A"]),
    ]
    for script, args in runs:
        assert _run(script, args, monkeypatch, answer=None) == 0
        out = capsys.readouterr().out
        hints = [line for line in out.splitlines() if "--by" in line or "--school" in line or "READ ONLY" in line]
        assert hints, (script, out)
        assert not any("<" in line or ">" in line for line in hints), (script, hints)


def test_the_school_can_be_set_up_again_once_its_practice_is_removed(db, monkeypatch):  # noqa: F811
    """After --even-if-used the school's assignments stay (listed by the script);
    remove_test_assignments.py clears them, and the same set can then be assigned
    to the same section again."""
    if db.bind.dialect.name == "sqlite":
        pytest.skip("SQLite enforces no foreign keys; this runs on Postgres (TEST_DATABASE_URL)")
    test_learning._CHAPTER_NUM.setdefault("T26R", 45)
    activity = _activity(db, "T26R")
    school, sa = _people_school(db, "T26R-school", marked=True)
    teacher = db.query(Teacher).filter(Teacher.school_id == school.id).one()
    learning_service.create_assignment(
        db, school=school, learning_activity=activity, assigned_by_user_id=teacher.user_id, class_name="5", section="A"
    )
    db.commit()
    assert _run("remove_unused_people", ["--school", school.name, "--even-if-used", "--by", sa.email, "--apply"], monkeypatch) == 0

    new_teacher = _make_teacher(db, school, "T26R-t2")
    _make_sectioned_student(db, school, "T26R-s2", class_name="5", section="A")
    db.commit()
    with pytest.raises(HTTPException) as refused:
        learning_service.create_assignment(
            db, school=school, learning_activity=activity, assigned_by_user_id=new_teacher.user_id, class_name="5", section="A"
        )
    db.rollback()
    assert refused.value.status_code == 409

    args = ["--school", school.name, "--class-name", "5", "--section", "A", "--by", sa.email, "--apply"]
    assert _run("remove_test_assignments", args, monkeypatch) == 0
    again = learning_service.create_assignment(
        db, school=school, learning_activity=activity, assigned_by_user_id=new_teacher.user_id, class_name="5", section="A"
    )
    db.commit()
    assert again.id is not None
