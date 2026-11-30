"""#251, A-017, A-018 (30 Nov 2026): a school is a test school only when a Super
Admin has marked it, and the two scripts that delete a school's data refuse any
other school, however exactly its name is typed.

- scripts/mark_test_school.py sets or removes the mark; --apply needs --by with an
  active Super Admin's email, and writes platform.school_test_mark_changed naming
  that account, in the same commit.
- scripts/remove_unused_people.py and scripts/remove_test_assignments.py refuse an
  unmarked school before anything is read or asked; --apply needs --by; their audit
  rows carry the Super Admin and are built as JSON (a quote in a name used to break
  remove_unused_people's row).
- remove_test_assignments.py needs --class-name: section A no longer means section
  A of every class.
"""
import builtins
import importlib
import json
import sys
from datetime import date, datetime, timezone

import pytest

from app import database
from app.models import (
    Assignment,
    AssignmentTarget,
    Attempt,
    AttemptAnswer,
    AuditLog,
    Evaluation,
    School,
    Student,
    Teacher,
    User,
)
from app.services import learning_service
from tests import test_learning
from tests.test_learning import (
    _ac,
    _add_question,
    _make_chapter_with_skills,
    _make_school,
    _make_school_admin,
    _make_sectioned_student,
    _make_super_admin,
    _make_teacher,
    _publish,
    create_assignment_again,
)

test_learning._CHAPTER_NUM.setdefault("T251", 36)


@pytest.fixture
def db(db_session, monkeypatch):
    """The scripts open SessionLocal(); hand them this test's session."""

    class _Keep:
        def __call__(self):
            return self

        def __getattr__(self, name):
            return getattr(db_session, name)

        def close(self):
            pass

    monkeypatch.setattr(database, "SessionLocal", _Keep())
    return db_session


def _run(script, args, monkeypatch, answer="YES"):
    monkeypatch.setattr(sys, "argv", [script, *args])
    if answer is None:
        def _no_prompt(_p=""):
            raise AssertionError("asked for YES when it should have refused first")
        monkeypatch.setattr(builtins, "input", _no_prompt)
    else:
        monkeypatch.setattr(builtins, "input", lambda _p="": answer)
    return importlib.import_module(f"scripts.{script}").main()


def _rows(db, event_type, school_id):
    out = []
    for row in db.query(AuditLog).filter(AuditLog.event_type == event_type).all():
        data = json.loads(row.event_data_json or "{}")
        if data.get("schoolId") == school_id:
            out.append((row, data))
    return out


# --- the mark itself -------------------------------------------------------------


def test_a_school_is_not_a_test_school_until_marked(db):
    school = _make_school(db, "T251-new")
    db.commit()
    db.expire_all()
    assert db.get(School, school.id).is_test is False
    column = School.__table__.c.is_test
    assert column.nullable is False and column.server_default is not None


def test_mark_script_lists_reads_and_marks_with_a_super_admin(db, monkeypatch, capsys):
    school = _make_school(db, "T251-mark")
    sa = _make_super_admin(db, "t251-mark")
    db.commit()

    assert _run("mark_test_school", [], monkeypatch, answer=None) == 0
    assert f'"{school.name}"' in capsys.readouterr().out

    assert _run("mark_test_school", ["--school", school.name], monkeypatch, answer=None) == 0
    assert "READ ONLY" in capsys.readouterr().out
    db.expire_all()
    assert db.get(School, school.id).is_test is False

    by = sa.email.upper()  # matched lowercased, as sign-in matches
    assert _run("mark_test_school", ["--school", school.name, "--by", by, "--apply"], monkeypatch) == 0
    db.expire_all()
    assert db.get(School, school.id).is_test is True
    [(row, data)] = _rows(db, "platform.school_test_mark_changed", school.id)
    assert row.user_id == sa.id
    assert data["isTest"] is True and data["was"] is False and data["schoolName"] == school.name

    # Marking a marked school changes and records nothing.
    assert _run("mark_test_school", ["--school", school.name, "--by", sa.email, "--apply"], monkeypatch, answer=None) == 0
    assert "already" in capsys.readouterr().out
    assert len(_rows(db, "platform.school_test_mark_changed", school.id)) == 1

    assert _run("mark_test_school", ["--school", school.name, "--unmark", "--by", sa.email, "--apply"], monkeypatch) == 0
    db.expire_all()
    assert db.get(School, school.id).is_test is False
    rows = _rows(db, "platform.school_test_mark_changed", school.id)
    assert len(rows) == 2 and any(d["isTest"] is False and d["was"] is True for _r, d in rows)


@pytest.mark.parametrize("who", ["nobody", "teacher", "school_admin", "inactive_super_admin", "unknown"])
def test_only_an_active_super_admin_can_be_named_by(db, monkeypatch, capsys, who):
    school = _make_school(db, f"T251-by-{who}")
    by = {
        "nobody": None,
        "teacher": lambda: db.get(User, _make_teacher(db, school, f"t251-{who}").user_id).email,
        "school_admin": lambda: _make_school_admin(db, school, f"t251-{who}").email,
        "inactive_super_admin": None,
        "unknown": lambda: "nobody-here@example.com",
    }[who]
    if who == "inactive_super_admin":
        sa = _make_super_admin(db, f"t251-{who}")
        sa.is_active = False
        email = sa.email
    else:
        email = by() if by else None
    db.commit()
    args = ["--school", school.name, "--apply"] + (["--by", email] if email else [])
    assert _run("mark_test_school", args, monkeypatch, answer=None) == 1
    assert "active Super Admin" in capsys.readouterr().out
    db.expire_all()
    assert db.get(School, school.id).is_test is False
    assert _rows(db, "platform.school_test_mark_changed", school.id) == []


# --- remove_unused_people.py (A-017) ----------------------------------------------


def _people_school(db, sx, *, marked, name=None):
    school = _make_school(db, sx)
    if name:
        school.name = name
    school.is_test = marked
    _make_teacher(db, school, f"{sx}-t")
    _make_sectioned_student(db, school, f"{sx}-s", class_name="5", section="A")
    sa = _make_super_admin(db, sx.lower())
    db.commit()
    return school, sa


@pytest.mark.parametrize("even_if_used", [False, True])
def test_remove_people_refuses_an_unmarked_school_before_anything(db, monkeypatch, capsys, even_if_used):
    school, sa = _people_school(db, f"T251-rp-{int(even_if_used)}", marked=False)
    args = ["--school", school.name, "--by", sa.email, "--apply"] + (["--even-if-used"] if even_if_used else [])
    assert _run("remove_unused_people", args, monkeypatch, answer=None) == 1
    assert "not marked as a test school" in capsys.readouterr().out
    assert db.query(Student).filter(Student.school_id == school.id).count() == 1
    assert db.query(Teacher).filter(Teacher.school_id == school.id).count() == 1


def test_remove_people_apply_needs_a_super_admin(db, monkeypatch, capsys):
    school, _sa = _people_school(db, "T251-rp-by", marked=True)
    assert _run("remove_unused_people", ["--school", school.name, "--apply"], monkeypatch, answer=None) == 1
    assert "active Super Admin" in capsys.readouterr().out
    assert db.query(Student).filter(Student.school_id == school.id).count() == 1


def test_remove_people_audit_row_names_the_super_admin_and_survives_a_quote(db, monkeypatch):
    school, sa = _people_school(db, "T251-rp-q", marked=True, name='St. Mary\'s "Krama" Test School T251')
    assert _run("remove_unused_people", ["--school", school.name, "--by", sa.email, "--apply"], monkeypatch) == 0
    [(row, data)] = _rows(db, "school.unused_people_removed", school.id)
    assert row.user_id == sa.id
    assert data["school"] == school.name
    assert data["students"] == 1 and data["teachers"] == 1 and data["evenIfUsed"] is False


def _activity(db, sx):
    chapter, (skill,) = _make_chapter_with_skills(db, sx, n_skills=1)
    _add_question(db, skill, f"{sx}-P01-01", assignment_code=_ac(sx, "P01"))
    db.commit()
    [activity] = learning_service.generate_activities_for_chapter(db, chapter, created_by_user_id=None)
    _publish(db, activity)
    return activity


def test_even_if_used_on_a_marked_school_leaves_no_work_behind(db, monkeypatch):
    """The decision keeps --even-if-used for test schools. On Postgres this
    proves the student's target, attempt, answers and evaluations really go
    (SQLite enforces no foreign keys, so there it would prove nothing). The work
    goes by the database's ON DELETE CASCADE from students down (migration
    1c1e826a3e7d), not by the script."""
    from app.models import Question

    if db.bind.dialect.name == "sqlite":
        pytest.skip("SQLite enforces no foreign keys; this runs on Postgres (TEST_DATABASE_URL)")

    activity = _activity(db, "T251")
    school, sa = _people_school(db, "T251-deep", marked=True)
    student = db.query(Student).filter(Student.school_id == school.id).one()
    db.get(User, student.user_id).last_active_at = datetime.now(timezone.utc)
    assignment = learning_service.create_assignment(
        db, school=school, learning_activity=activity, assigned_by_user_id=None, class_name="5", section="A"
    )
    db.commit()
    target = db.query(AssignmentTarget).filter(AssignmentTarget.assignment_id == assignment.id).one()
    attempt = learning_service.start_attempt(db, student, target.id)
    q = db.query(Question).filter(Question.code == "T251-P01-01").one()
    learning_service.save_answer(db, student, attempt.id, q.id, "A")
    learning_service.submit_attempt(db, student, attempt.id)
    db.commit()
    student_id, target_id, attempt_id = student.id, target.id, attempt.id
    assert db.query(AttemptAnswer).filter(AttemptAnswer.attempt_id == attempt_id).count() == 1

    args = ["--school", school.name, "--even-if-used", "--by", sa.email, "--apply"]
    assert _run("remove_unused_people", args, monkeypatch) == 0
    db.expire_all()
    assert db.query(Student).filter(Student.id == student_id).count() == 0
    assert db.query(AssignmentTarget).filter(AssignmentTarget.id == target_id).count() == 0
    assert db.query(Attempt).filter(Attempt.id == attempt_id).count() == 0
    assert db.query(AttemptAnswer).filter(AttemptAnswer.attempt_id == attempt_id).count() == 0
    assert db.query(Evaluation).filter(Evaluation.attempt_id == attempt_id).count() == 0
    [(_row, data)] = _rows(db, "school.unused_people_removed", school.id)
    assert data["evenIfUsed"] is True


# --- remove_test_assignments.py (A-018) -------------------------------------------


def _section_school(db, sx, *, marked):
    activity = _activity(db, sx)
    school = _make_school(db, f"{sx}-school")
    school.is_test = marked
    _make_sectioned_student(db, school, f"{sx}-7a", class_name="7", section="A")
    _make_sectioned_student(db, school, f"{sx}-6a", class_name="6", section="A")
    sa = _make_super_admin(db, f"{sx.lower()}-ta")
    db.commit()
    seven = learning_service.create_assignment(db, school=school, learning_activity=activity, assigned_by_user_id=None, class_name="7", section="A")
    six = learning_service.create_assignment(db, school=school, learning_activity=activity, assigned_by_user_id=None, class_name="6", section="A")
    db.commit()
    return school, sa, seven.id, six.id


def test_remove_assignments_refuses_an_unmarked_school(db, monkeypatch, capsys):
    test_learning._CHAPTER_NUM.setdefault("T25A", 37)
    school, sa, seven, six = _section_school(db, "T25A", marked=False)
    args = ["--school", school.name, "--class-name", "7", "--section", "A", "--by", sa.email, "--apply"]
    assert _run("remove_test_assignments", args, monkeypatch, answer=None) == 1
    assert "not marked as a test school" in capsys.readouterr().out
    assert db.query(Assignment).filter(Assignment.id.in_([seven, six])).count() == 2


def test_remove_assignments_needs_a_class(db, monkeypatch):
    with pytest.raises(SystemExit) as stop:
        _run("remove_test_assignments", ["--school", "Anything", "--section", "A"], monkeypatch, answer=None)
    assert stop.value.code == 2


def test_remove_assignments_touches_only_the_named_class_and_records_who(db, monkeypatch, capsys):
    test_learning._CHAPTER_NUM.setdefault("T25B", 38)
    school, sa, seven, six = _section_school(db, "T25B", marked=True)

    # A class with nothing set lists the classes that have practice.
    assert _run("remove_test_assignments", ["--school", school.name, "--class-name", "8", "--section", "A"], monkeypatch, answer=None) == 0
    assert "Classes with practice in section A: 6, 7" in capsys.readouterr().out

    args = ["--school", school.name, "--class-name", "7", "--section", "A", "--apply"]
    assert _run("remove_test_assignments", args, monkeypatch, answer=None) == 1  # no --by
    assert db.query(Assignment).filter(Assignment.id == seven).count() == 1

    assert _run("remove_test_assignments", [*args, "--by", sa.email], monkeypatch) == 0
    assert db.query(Assignment).filter(Assignment.id == seven).count() == 0
    assert db.query(Assignment).filter(Assignment.id == six).count() == 1
    [(row, data)] = _rows(db, "school.test_assignments_removed", school.id)
    assert row.user_id == sa.id and data["className"] == "7" and data["section"] == "A"


def test_remove_assignments_dash_means_practice_with_no_class(db, monkeypatch):
    test_learning._CHAPTER_NUM.setdefault("T25C", 39)
    school, sa, seven, six = _section_school(db, "T25C", marked=True)
    activity = db.get(Assignment, seven).learning_activity
    # A row with a section and no class, as Foundation Repair writes one
    # (class_name=None, section from the teacher's scope).
    no_class = create_assignment_again(
        db, school=school, learning_activity=activity, assigned_by_user_id=None, class_name="7", section="A"
    )
    no_class.class_name = None
    db.commit()
    no_class_id = no_class.id
    args = ["--school", school.name, "--class-name", "-", "--section", "A", "--by", sa.email, "--apply"]
    assert _run("remove_test_assignments", args, monkeypatch) == 0
    assert db.query(Assignment).filter(Assignment.id == no_class_id).count() == 0
    assert db.query(Assignment).filter(Assignment.id.in_([seven, six])).count() == 2


def test_issued_reports_still_refuse_a_marked_school(db, monkeypatch, capsys):
    from app.models.curriculum import ClassLevel
    from app.models.weekly_report import WeeklyReportIssue

    test_learning._CHAPTER_NUM.setdefault("T25D", 40)
    school, sa, seven, _six = _section_school(db, "T25D", marked=True)
    level = db.query(ClassLevel).first()
    db.add(WeeklyReportIssue(school_id=school.id, class_level_id=level.id, section="A", week_start=date(2026, 11, 23)))
    db.commit()
    args = ["--school", school.name, "--class-name", "7", "--section", "A", "--by", sa.email, "--apply"]
    assert _run("remove_test_assignments", args, monkeypatch, answer=None) == 1
    assert "weekly reports" in capsys.readouterr().out
    assert db.query(Assignment).filter(Assignment.id == seven).count() == 1
