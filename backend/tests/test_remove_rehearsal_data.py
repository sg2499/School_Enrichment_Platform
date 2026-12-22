"""scripts/remove_rehearsal_data.py (Phase 6 F5, 22 Dec 2026): the rehearsal's
leftovers go from the two test schools, and nothing else does.

Every test builds both schools as they are on production: the plan's rows with
the plan's own counts, beside the neighbours that must stay. "Nothing else" is
checked on content, column by column, not only on row counts: removing an
account quietly empties "by" columns elsewhere, which a count can't see.
"""
import copy
import json
import re
import sys
import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from app.database import Base
from app.models import (
    AcademicYear,
    AnswerAttachment,
    Assignment,
    AssignmentTarget,
    Attempt,
    AttemptAnswer,
    AuditLog,
    Evaluation,
    LearningActivity,
    MockPaper,
    School,
    StoredFile,
    Student,
    Teacher,
    TeacherSectionAssignment,
    User,
    UserSession,
    WeeklyReport,
    WeeklyReportIssue,
    WeeklyReportNote,
)
from app.models.papers import MockPaperSlot
from app.models.report_card import ReportCardIssue, ReportSettings, StudentTermRecord
from scripts import remove_rehearsal_data as script
from tests.test_learning import (
    _add_question,
    _make_chapter_with_skills,
    _make_school_admin,
    _make_sectioned_student,
    _make_super_admin,
    _make_teacher,
)

BEGAN = datetime(2026, 12, 18, 14, 30, tzinfo=UTC)
BEFORE = datetime(2026, 11, 19, 8, 53, tzinfo=UTC)


def _add(db, model, **values):
    row = model(**values)
    db.add(row)
    db.flush()
    return row


class World:
    """Both schools. `plan` is the script's own PLAN with this test's ids."""

    def __init__(self, db, monkeypatch, tag):
        self.db, self.tag = db, tag
        plan = copy.deepcopy(script.PLAN)
        text = json.dumps(plan, default=str)
        self.new = {old: str(uuid.uuid4()) for old in set(re.findall(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", text))}
        self.sa = _make_super_admin(db, f"f5-{tag}")
        chapter, (lesson, _other) = _make_chapter_with_skills(db, f"F5{tag}")
        self.level, self.course = chapter.board_course.class_level_id, chapter.board_course_id
        self.new[script.CLASS_5] = self.level
        self.question = _add_question(db, lesson, f"F5{tag}-Q1", assignment_code="CH91-A-S01")
        self.activity = _add(db, LearningActivity, chapter_id=chapter.id, concept_lesson_id=lesson.id,
                             activity_type="CORE_PRACTICE", title=f"Set {tag}", sequence=1, status="PUBLISHED")

        def swap(value):
            if isinstance(value, dict):
                return {k: swap(v) for k, v in value.items()}
            if isinstance(value, (list, tuple)):
                return type(value)(swap(v) for v in value)
            if isinstance(value, str):
                if value in ("ABC Public School", "Krama Demo School") or value.startswith(("TCH-", "STU-")):
                    return f"{value}-{tag}"
                return self.new.get(value, value)
            return value

        self.plan = swap(plan)
        monkeypatch.setattr(script, "PLAN", self.plan)
        self.abc, self.demo = self.plan
        self._abc()
        self._demo()
        db.commit()

    def person(self, school, key, code, role):
        user = _add(self.db, User, id=key, full_name=code, email=f"{code}@example.com".lower(), password_hash="x", role=role)
        model, column = (Teacher, "teacher_code") if role == "TEACHER" else (Student, "student_code")
        extra = {} if role == "TEACHER" else {"class_name": "5", "section": "Z"}
        return user, _add(self.db, model, user_id=user.id, school_id=school.id, **{column: code}, **extra)

    def practice(self, school, key, created, students, attempts, by):
        a = _add(self.db, Assignment, id=key, school_id=school.id, learning_activity_id=self.activity.id, class_name="5",
                 section="A", class_level_id=self.level, board_course_id=self.course, assigned_by_user_id=by, created_at=created)
        for n, student in enumerate(students):
            target = _add(self.db, AssignmentTarget, assignment_id=a.id, student_id=student.id)
            for number in range(1, (attempts if n == 0 else 0) + 1):
                attempt = _add(self.db, Attempt, assignment_target_id=target.id, attempt_number=number, status="EVALUATED")
                answer = _add(self.db, AttemptAnswer, attempt_id=attempt.id, question_id=self.question.id, response_text="42",
                              graded_by_user_id=by)
                _add(self.db, Evaluation, attempt_id=attempt.id, max_score=1, finalised_by_user_id=by)
                if number == 1:
                    key_ = f"f5/{uuid.uuid4()}"
                    _add(self.db, StoredFile, key=key_, data=b"%PDF-1.4 " + key_.encode())
                    _add(self.db, AnswerAttachment, student_id=student.id, question_id=self.question.id,
                         attempt_answer_id=answer.id, filename="w.pdf", content_type="application/pdf", size_bytes=9,
                         page_count=1, sha256="0" * 64, storage_backend="database", storage_key=key_, uploaded_by_user_id=student.user_id)
        return a

    def week(self, school, key, week, status, issued, students, by, pages):
        issue = _add(self.db, WeeklyReportIssue, id=key, school_id=school.id, class_level_id=self.level, section="A",
                     week_start=week, status=status, issued_at=issued, issued_by_user_id=by)
        for n in range(pages):
            _add(self.db, WeeklyReport, issue_id=issue.id, school_id=school.id, student_id=students[n].id, sequence=n + 1, report_json="{}")
        return issue

    def _abc(self):
        db, p, tag = self.db, self.abc, self.tag
        school = self.abc_school = _add(db, School, id=p["school"], name=p["name"], board="ICSE", city="Kolkata", is_test=True)
        admin = _make_school_admin(db, school, f"f5abc-{tag}")
        neha = _make_teacher(db, school, f"f5neha-{tag}")
        kids = self.kids = [_make_sectioned_student(db, school, f"f5a{i}-{tag}", class_name="5", section="A") for i in range(6)]
        for item, (students, attempts) in zip(p["practice"], [(kids, 3), (kids[:2], 0), (kids[:1], 1)]):
            self.practice(school, item, BEGAN, students, attempts, neha.user_id)
        self.kept_set = self.practice(school, str(uuid.uuid4()), BEFORE, kids, 1, neha.user_id)
        [(key, week, status)] = p["weekly_issues"]
        self.week(school, key, week, status, BEGAN, kids, admin.id, 6)
        self.week(school, str(uuid.uuid4()), date(2026, 11, 16), "WITHDRAWN", BEFORE, kids, admin.id, 6)
        # The note is found by the child's id, so the plan is given this one's.
        [(_child, level, section, week, begins)] = p["weekly_notes"]
        p["weekly_notes"] = [(kids[0].id, level, section, week, begins)]
        for monday, words in ((week, f"{begins}: shown clearly"), (date(2026, 12, 7), "A real note")):
            _add(db, WeeklyReportNote, school_id=school.id, class_level_id=self.level, section="A", week_start=monday,
                 student_id=kids[0].id, note=words, updated_by_user_id=neha.user_id)
        [(key, label, current)] = p["years"]
        year = self.abc_year = _add(db, AcademicYear, id=key, school_id=school.id, label=label, start_date=date(2026, 4, 1),
                                    end_date=date(2027, 3, 31), is_current=current)
        _add(db, ReportSettings, school_id=school.id, academic_year_id=year.id, areas_json="[]", scale_json="[]")
        _add(db, StudentTermRecord, school_id=school.id, academic_year_id=year.id, student_id=kids[0].id, term="TERM_1")
        rohit = Teacher(user_id=_add(db, User, full_name="R", email=f"r-{tag}@example.com", password_hash="x", role="TEACHER").id,
                        school_id=school.id, teacher_code=p["class_rows"][0][1])
        db.add(rohit)
        db.flush()
        [(key, code)] = p["teachers"]
        self.gone_teacher, teacher = self.person(school, key, code, "TEACHER")
        day = date(2026, 12, 18)

        def row(who, section, start, end, key=None):
            _add(db, TeacherSectionAssignment, id=key or str(uuid.uuid4()), school_id=school.id, teacher_id=who.id,
                 class_level_id=self.level, section=section, board_course_id=self.course, start_date=start, end_date=end)

        row(rohit, "Z", day, day, p["class_rows"][0][0])
        row(rohit, "A", date(2026, 12, 8), date(2026, 12, 8))
        row(neha, "A", date(2026, 12, 8), None)
        for _ in range(3):
            row(teacher, "Z", day, day)
        for key, code in p["students"]:
            self.person(school, key, code, "STUDENT")
        _add(db, UserSession, user_id=self.gone_teacher.id)
        _add(db, UserSession, user_id=neha.user_id)
        self.log = [_add(db, AuditLog, user_id=u, event_type="auth.login.success").id for u in (self.gone_teacher.id, neha.user_id)]

    def _demo(self):
        db, p, tag = self.db, self.demo, self.tag
        school = self.demo_school = _add(db, School, id=p["school"], name=p["name"], board="CBSE", city="Kolkata", is_test=True)
        ajay = self.ajay = _make_school_admin(db, school, f"f5demo-{tag}")
        kids = [_make_sectioned_student(db, school, f"f5d{i}-{tag}", class_name="5", section="A") for i in range(25)]
        for key, week, status in p["weekly_issues"]:
            self.week(school, key, week, status, datetime(2026, 12, 21, 6, tzinfo=UTC), kids, ajay.id, 25)
        self.week(school, str(uuid.uuid4()), date(2026, 11, 9), "ISSUED", BEFORE, kids, ajay.id, 25)
        [(key, label, current)] = p["years"]
        _add(db, AcademicYear, id=key, school_id=school.id, label=label, start_date=date(2027, 4, 1), end_date=date(2028, 3, 31), is_current=current)
        kept = _add(db, AcademicYear, school_id=school.id, label="2026-27", start_date=date(2026, 4, 1), end_date=date(2027, 3, 31), is_current=True)
        _add(db, ReportCardIssue, school_id=school.id, academic_year_id=kept.id, class_level_id=self.level, section="A",
             card_term="TERM_1", issued_by_user_id=ajay.id)
        two = self.admin_two = _make_school_admin(db, school, f"f5two-{tag}")
        old, two_id = two.id, p["admins"][0]
        p["admins"][0] = old  # the helper makes its own id
        assert two_id != old
        two.is_active = False
        _add(db, UserSession, user_id=two.id)
        self.log.append(_add(db, AuditLog, user_id=two.id, event_type="auth.login.success").id)
        for key, title, status in (*[(k, t, "WITHDRAWN") for k, t in p["papers"]], (str(uuid.uuid4()), "Real paper", "APPROVED")):
            paper = _add(db, MockPaper, id=key, school_id=school.id, class_level_id=self.level, section="A", board_course_id=self.course,
                         title=title, status=status, format_json="{}", chapter_ids_json="[]", opens_at=BEGAN, closes_at=BEGAN,
                         created_by_user_id=ajay.id)
            for n in range(3):
                _add(db, MockPaperSlot, paper_id=paper.id, section_index=0, position=n, marks=1, kind="MCQ")


def _snapshot(db):
    db.expire_all()
    out = {}
    for table in Base.metadata.tables.values():
        [pk] = table.primary_key.columns
        out[table.name] = {r._mapping[pk.name]: dict(r._mapping) for r in db.execute(select(table))}
    return out


@pytest.fixture()
def world(db_session, monkeypatch):
    return World(db_session, monkeypatch, uuid.uuid4().hex[:6].upper())


@pytest.fixture()
def run(db_session, monkeypatch, capsys, tmp_path):
    from app import database

    class _Keep:
        def __call__(self):
            return self

        def __getattr__(self, name):
            return getattr(db_session, name)

        def close(self):
            pass

    monkeypatch.setattr(database, "SessionLocal", _Keep())

    def go(*args, answer="YES"):
        record = tmp_path / "record.json"
        monkeypatch.setattr(sys, "argv", ["remove_rehearsal_data", "--record", str(record), *args])
        monkeypatch.setattr("builtins.input", answer if callable(answer) else lambda _prompt="": answer)
        status = script.main()
        out = capsys.readouterr().out
        found = re.search(r"Code: (\S+)", out)
        return status, out, (found.group(1) if found else None), record

    return go


def test_the_read_only_run_writes_nothing_and_lists_the_plan(db_session, world, run):
    before = _snapshot(db_session)
    status, out, code, record = run()
    assert status == 0 and "READ ONLY" in out and code
    assert not record.exists()
    assert _snapshot(db_session) == before
    for line in ("9  assignment_targets", "4  attempts", "50  weekly_reports", "4  teacher_section_assignments", "1  school_admins"):
        assert line in out


def test_exactly_the_plan_goes_and_every_other_row_is_as_it_was(db_session, world, run):
    from app.services.teacher_assignment_service import school_year_start

    db, w = db_session, world
    year_start = school_year_start(db, w.abc_school.id, date(2026, 12, 22))
    before = _snapshot(db)
    _s, _o, code, _r = run()
    status, out, _c, record = run("--by", w.sa.email, "--code", code, "--apply")
    assert status == 0, out
    after = _snapshot(db)

    gone = {name: set(rows) - set(after[name]) for name, rows in before.items()}
    counts = {name: len(ids) for name, ids in gone.items() if ids}
    assert counts == {
        "assignments": 3, "assignment_targets": 9, "attempts": 4, "attempt_answers": 4, "evaluations": 4,
        "answer_attachments": 2, "stored_files": 2,
        "weekly_report_issues": 3, "weekly_reports": 56, "weekly_report_notes": 1,
        "academic_years": 2, "report_settings": 1, "student_term_records": 1, "teacher_section_assignments": 4,
        "teachers": 1, "students": 2, "school_admins": 1, "users": 4, "user_sessions": 2,
        "mock_papers": 1, "mock_paper_slots": 3,
    }
    assert int(code.split("-")[0]) == sum(counts.values()) - counts["stored_files"]
    # Every row that stayed is the same in every column, except the activity
    # log's link to an account that has gone.
    changed = [
        (name, key, column)
        for name, rows in after.items() for key, row in rows.items() if key in before[name]
        for column, value in row.items() if value != before[name][key][column]
    ]
    assert sorted(changed) == sorted(("audit_logs", key, "user_id") for key in (w.log[0], w.log[2]))
    # And the only new rows are the record of the removal.
    added = {name: set(rows) - set(before[name]) for name, rows in after.items()}
    assert {name for name, ids in added.items() if ids} == {"audit_logs"}
    events = sorted(after["audit_logs"][k]["event_type"] for k in added["audit_logs"])
    assert events == sorted([
        "school.test_assignments_removed", "school.unused_people_removed", "mock_paper.deleted",
        "school.rehearsal_data_removed", "school.rehearsal_data_removed",
    ])
    assert {after["audit_logs"][k]["user_id"] for k in added["audit_logs"]} == {w.sa.id}

    # ABC has no school year again; a teacher's reading still starts on the same day.
    assert school_year_start(db, w.abc_school.id, date(2026, 12, 22)) == year_start == date(2026, 4, 1)

    # The way back holds the work, and no password, secret or session.
    text = record.read_text(encoding="utf-8")
    saved = json.loads(text)
    abc = next(s for s in saved["schools"] if s["id"] == w.abc["school"])
    assert len(abc["tables"]["attempts"]) == 4 and all(abc["pdfs"].values()) and len(abc["pdfs"]) == 2
    for secret in ("password_hash", "totp_secret", "totp_backup_codes_json", "user_sessions"):
        assert secret not in text

    status, out, code, _r = run()
    assert status == 0 and out.count("already removed") == 2 and code is None


def test_a_kept_row_the_removed_account_last_changed_only_loses_that_link(db_session, world, run):
    _s, out, plain, _r = run()
    assert "weekly_report_notes row(s) lose" not in out
    note = db_session.query(WeeklyReportNote).filter_by(school_id=world.abc["school"], note="A real note").one()
    note.updated_by_user_id = world.gone_teacher.id
    db_session.commit()
    before = _snapshot(db_session)["weekly_report_notes"][note.id]
    _s, out, code, _r = run()
    assert "(kept: 1 weekly_report_notes row(s) lose their updated_by_user_id)" in out and code != plain
    status, out, _c, _r = run("--by", world.sa.email, "--code", code, "--apply")
    assert status == 0, out
    after = _snapshot(db_session)["weekly_report_notes"][note.id]
    assert {k for k in after if after[k] != before[k]} == {"updated_by_user_id"} and after["updated_by_user_id"] is None


def test_a_delete_rule_that_differs_on_the_database_stops_it(db_session, world, run):
    from sqlalchemy import text

    if db_session.get_bind().dialect.name != "postgresql":
        pytest.skip("SQLite has no pg_constraint; production is Postgres")
    name = db_session.execute(text(
        "SELECT conname FROM pg_constraint WHERE conrelid = 'weekly_reports'::regclass AND confrelid = 'weekly_report_issues'::regclass"
    )).scalar()

    def rule(words):
        db_session.execute(text(f"ALTER TABLE weekly_reports DROP CONSTRAINT {name}"))
        db_session.execute(text(
            f"ALTER TABLE weekly_reports ADD CONSTRAINT {name} FOREIGN KEY (issue_id) REFERENCES weekly_report_issues (id) {words}"
        ))
        db_session.commit()

    rule("")
    try:
        status, out, code, _r = run()
        assert status == 1 and "weekly_reports.issue_id is '', not 'CASCADE'" in out and code is None
    finally:
        db_session.rollback()
        rule("ON DELETE CASCADE")


def _refuses(db, run, code, email, expected):
    before = _snapshot(db)
    status, out, _c, record = run("--by", email, "--code", code, "--apply")
    assert status == 1 and expected in out, out
    assert not record.exists()
    assert _snapshot(db) == before


def test_apply_needs_a_super_admin_the_code_and_yes(db_session, world, run):
    _s, _o, code, _r = run()
    _refuses(db_session, run, code, world.ajay.email, "is not one. Nothing written")
    _refuses(db_session, run, "1-00000000", world.sa.email, "Nothing written")
    before = _snapshot(db_session)
    status, out, _c, _r = run("--by", world.sa.email, "--code", code, "--apply", answer="yes")
    assert status == 0 and "Cancelled" in out
    assert _snapshot(db_session) == before


def _another_attempt(w):
    target = w.db.query(AssignmentTarget).filter_by(assignment_id=w.abc["practice"][1]).first()
    _add(w.db, Attempt, assignment_target_id=target.id)


def _a_scheme_on_the_year(w):
    from app.models import AssessmentScheme

    _add(w.db, AssessmentScheme, name="S", school_id=w.abc["school"], academic_year_id=w.abc["years"][0][0], lineage_id="x")


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (_another_attempt, "The plan has 4 attempts row(s), and there are 5"),
        (_a_scheme_on_the_year, "Rows outside the plan still depend on it: 1 assessment_schemes"),
        (lambda w: setattr(w.abc_school, "is_test", False), "is not marked as a test school"),
        (lambda w: setattr(w.demo_school, "name", "Another School"), "isn't the school with that id"),
        (lambda w: setattr(w.admin_two, "is_active", True), "isn't this school's deactivated admin"),
        (lambda w: setattr(w.ajay, "is_active", False), "no active admin"),
        (lambda w: setattr(w.db.get(Assignment, w.abc["practice"][0]), "created_at", BEFORE), "set in the rehearsal"),
        (lambda w: setattr(w.db.get(Assignment, w.abc["practice"][0]), "school_id", w.demo["school"]), "set in the rehearsal"),
        (lambda w: setattr(w.db.get(User, w.abc["students"][0][0]), "last_active_at", BEGAN), "has signed in"),
        (lambda w: setattr(w.db.get(MockPaper, w.demo["papers"][0][0]), "status", "APPROVED"), "isn't the withdrawn one"),
        (lambda w: w.db.delete(w.db.get(WeeklyReportIssue, w.demo["weekly_issues"][0][0])), "Only part of the plan is still there"),
        (lambda w: setattr(w.db.query(WeeklyReport).filter_by(issue_id=w.demo["weekly_issues"][0][0]).first(), "school_id", w.abc["school"]),
         "belongs to another school"),
        (lambda w: setattr(w.db.query(AssignmentTarget).filter_by(assignment_id=w.abc["practice"][0]).first(), "student_id",
                           w.db.query(Student).filter_by(school_id=w.demo["school"]).first().id), "a child of another school"),
    ],
)
def test_anything_not_as_the_plan_says_stops_it_all(db_session, world, run, change, expected):
    _s, _o, code, _r = run()
    change(world)
    db_session.commit()
    status, out, new_code, _r = run()
    assert status == 1 and expected in out and new_code is None, out
    _refuses(db_session, run, code, world.sa.email, expected)


def test_a_row_that_comes_while_the_question_is_open_stops_it(db_session, world, run):
    _s, _o, code, _r = run()

    def answers_late(_prompt=""):
        _add(db_session, UserSession, user_id=world.gone_teacher.id)
        db_session.commit()
        return "YES"

    status, out, _c, record = run("--by", world.sa.email, "--code", code, "--apply", answer=answers_late)
    assert status == 1 and "while the question was open" in out and not record.exists()
    assert db_session.get(User, world.gone_teacher.id) is not None


def test_if_anything_else_would_go_all_of_it_is_rolled_back(db_session, world, run, monkeypatch):
    """The last count is what stands between a mistake and a commit."""
    from scripts import remove_test_assignments

    real = remove_test_assignments.remove

    def one_too_many(db, *args, **kwargs):
        db.query(WeeklyReportNote).filter_by(school_id=world.abc["school"], note="A real note").delete(synchronize_session=False)
        return real(db, *args, **kwargs)

    monkeypatch.setattr(remove_test_assignments, "remove", one_too_many)
    _s, _o, code, _r = run()
    before = _snapshot(db_session)
    status, out, _c, _record = run("--by", world.sa.email, "--code", code, "--apply")
    assert status == 1 and "ROLLED BACK. weekly_report_notes: expected 1 to go, 2 went" in out
    assert _snapshot(db_session) == before


def test_the_record_never_goes_inside_the_repo(world, run, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["x", "--record", str(script.REPO_ROOT / "backend" / "r.json")])
    assert script.main() == 1
    assert "can't go inside the repo" in capsys.readouterr().out
