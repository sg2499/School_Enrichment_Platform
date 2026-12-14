"""Written work that no teacher can mark now (NEW-P4-4, 14 Dec 2026).

Who marks a child's written answer is one rule (#277, Phase 4 Batch 7):
the section's teacher now marks everything set for it this school year;
every teacher keeps read-only sight of what was set while they taught it;
practice set for chosen students is marked by whoever set it. Four kinds
of work fall outside that rule, and only an admin can mark them:

  LAST_YEAR     the work was set before this school year began, and no
                teacher who holds the class now taught it then or set it
                (Shailesh, 10 Dec 2026: a new year's teacher does not see
                last year's children's answers). Assigning a teacher does
                not change that, so it is named first;
  NO_TEACHER    this school year's work in a section with no teacher now
                (its teacher was ended with no successor, or deactivated);
                the next teacher assigned marks it;
  TEACHER_LEFT  practice set for chosen students, whose teacher is no
                longer active;
  SET_BY_ADMIN  practice an admin set for chosen students, which no teacher
                can mark.

unmarked_without_teacher lists them for one school. Whether an item is
listed is decided by asking the marking routes' OWN checks
(practice_access_service.can_act_on_assignment; for a mock paper,
mock_paper_service.load_paper and mock_sitting_service.can_mark) of every
active teacher who could mark it -- the section's current teachers and the
teacher who set it -- so this list cannot disagree with who can actually
mark. Waiting work is a handful of rows per school, so each is checked in
Python rather than through a second SQL form of the rule.

Shailesh's decisions (14 Dec 2026): a school admin marks these on
Unassigned Marking; a Super Admin sees the same list for one school at a
time, read-only on screen. (The practice /grades API's older Super Admin
permission is unchanged: NEW-P44-3.)

Cost: every PENDING_REVIEW attempt in the school is read and each piece of
work is checked per teacher who could mark it -- fine at a school's size
today; a SQL prefilter is NEW-P44-4.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session

from app.models import (
    Assignment,
    AssignmentTarget,
    Attempt,
    AttemptAnswer,
    BoardCourse,
    ClassLevel,
    Evaluation,
    Student,
    Teacher,
    TeacherSectionAssignment,
    User,
)
from app.models.papers import MockPaper, MockPaperAnswer, MockPaperSitting
from app.services import learning_service, practice_access_service, teacher_assignment_service
from app.services.practice_access_service import Viewer

NO_TEACHER = "NO_TEACHER"
LAST_YEAR = "LAST_YEAR"
TEACHER_LEFT = "TEACHER_LEFT"
SET_BY_ADMIN = "SET_BY_ADMIN"

SELF_PRACTICE = "SELF_PRACTICE"


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return aware.astimezone(teacher_assignment_service.IST).isoformat()


class _Teachers:
    """Active teachers of one school, as Viewers, built once per request."""

    def __init__(self, db: Session, school_id: str):
        self.db = db
        self.school_id = school_id
        self._viewers: dict[str, Viewer | None] = {}
        self._holders: dict[tuple, list[str]] | None = None

    def viewer_for_user(self, user_id: str | None) -> Viewer | None:
        """The Viewer of an ACTIVE teacher of this school, or None."""
        if not user_id:
            return None
        if user_id not in self._viewers:
            row = (
                self.db.query(Teacher, User)
                .join(User, User.id == Teacher.user_id)
                .filter(Teacher.user_id == user_id)
                .first()
            )
            viewer = None
            if row is not None:
                teacher, user = row
                if teacher.is_active and user.is_active and user.role == "TEACHER" and teacher.school_id == self.school_id:
                    viewer = practice_access_service.resolve_viewer(self.db, user)
            self._viewers[user_id] = viewer
        return self._viewers[user_id]

    def holders(self, triple: tuple) -> list[Viewer]:
        """The active teachers who hold this (class level, section, course)
        now. A holder whose account is inactive is no one."""
        if self._holders is None:
            self._holders = defaultdict(list)
            rows = (
                self.db.query(TeacherSectionAssignment, Teacher)
                .join(Teacher, Teacher.id == TeacherSectionAssignment.teacher_id)
                .filter(TeacherSectionAssignment.school_id == self.school_id, TeacherSectionAssignment.end_date.is_(None))
                .all()
            )
            for row, teacher in rows:
                self._holders[(row.class_level_id, row.section, row.board_course_id)].append(teacher.user_id)
        out = []
        for user_id in self._holders.get(triple, []):
            viewer = self.viewer_for_user(user_id)
            if viewer is not None:
                out.append(viewer)
        return out


def _practice_markable(db: Session, teachers: _Teachers, assignment: Assignment) -> bool:
    """Some active teacher -- one holding the section now, or its maker --
    passes the marking route's own check."""
    scope = practice_access_service.assignment_scope(assignment)
    candidates = list(teachers.holders(scope)) if scope else []
    maker = teachers.viewer_for_user(assignment.assigned_by_user_id)
    if maker is not None and all(maker.user.id != v.user.id for v in candidates):
        candidates.append(maker)
    return any(practice_access_service.can_act_on_assignment(db, v, assignment) for v in candidates)


def _paper_markable(db: Session, teachers: _Teachers, paper: MockPaper) -> bool:
    from app.services import mock_paper_service, mock_sitting_service

    triple = (paper.class_level_id, paper.section, paper.board_course_id)
    candidates = list(teachers.holders(triple))
    maker = teachers.viewer_for_user(paper.created_by_user_id)
    if maker is not None and all(maker.user.id != v.user.id for v in candidates):
        candidates.append(maker)
    for viewer in candidates:
        try:
            _paper, entry = mock_paper_service.load_paper(db, viewer, paper.id)
        except HTTPException:
            continue
        if mock_sitting_service.can_mark(viewer, entry):
            return True
    return False


def _reason(*, scoped: bool, created_at: datetime, year_start: date, maker_is_teacher: bool) -> str:
    """Why only an admin can mark it. Last year's work first: assigning a
    teacher clears only this year's work of a class with no teacher."""
    if not scoped:
        return TEACHER_LEFT if maker_is_teacher else SET_BY_ADMIN
    if teacher_assignment_service.india_date(created_at) < year_start:
        return LAST_YEAR
    # This year's work no one can mark: the class has no active teacher now
    # (one who held it would mark it: teaches_now_this_year).
    return NO_TEACHER


def _set_by(assignment_reason: str | None, user_id: str | None, users: dict[str, User], teachers: dict[str, Teacher]) -> dict:
    """Who set it, as the screen names them: the student for their own
    practice, or the person, marked when their account is no longer active."""
    if assignment_reason == SELF_PRACTICE:
        return {"name": None, "kind": "STUDENT", "active": True}
    user = users.get(user_id) if user_id else None
    if user is None:
        return {"name": None, "kind": "UNKNOWN", "active": True}
    teacher = teachers.get(user.id)
    active = bool(user.is_active and (teacher.is_active if teacher else True))
    kind = "TEACHER" if user.role == "TEACHER" else "ADMIN"
    return {"name": user.full_name, "kind": kind, "active": active}


def _labels(db: Session, triples: set[tuple]) -> dict[tuple, str]:
    levels = {c.id: c for c in db.query(ClassLevel).filter(ClassLevel.id.in_({t[0] for t in triples if t[0]}))} if triples else {}
    courses = {c.id: c for c in db.query(BoardCourse).filter(BoardCourse.id.in_({t[2] for t in triples if t[2]}))} if triples else {}
    out = {}
    for level_id, section, course_id in triples:
        level = levels.get(level_id)
        course = courses.get(course_id)
        out[(level_id, section, course_id)] = f"{level.code if level else ''}{section or ''} {course.display_name if course else ''}".strip()
    return out


def unmarked_without_teacher(db: Session, school_id: str, *, now: datetime | None = None) -> dict:
    """Everything in this school with a written answer waiting for a mark
    that no active teacher can give. Hands in timed-out mock sittings first
    (as opening a paper's Marking does), so a paper nobody has opened is not
    missed. The caller commits."""
    from app.services import mock_sitting_service

    mock_sitting_service.settle_timed_out(db, school_id=school_id, now=now)
    year_start = teacher_assignment_service.school_year_start(db, school_id)
    teachers = _Teachers(db, school_id)
    items: list[dict] = []

    # --- practice ------------------------------------------------------------------------------
    rows = (
        db.query(Attempt, AssignmentTarget, Assignment)
        .join(Evaluation, Evaluation.attempt_id == Attempt.id)
        .join(AssignmentTarget, AssignmentTarget.id == Attempt.assignment_target_id)
        .join(Assignment, Assignment.id == AssignmentTarget.assignment_id)
        .filter(Evaluation.review_status == "PENDING_REVIEW", Assignment.school_id == school_id)
        .order_by(Attempt.submitted_at.asc(), Attempt.id.asc())
        .all()
    )
    by_assignment: dict[str, list] = defaultdict(list)
    assignments: dict[str, Assignment] = {}
    for attempt, target, assignment in rows:
        by_assignment[assignment.id].append((attempt, target))
        assignments[assignment.id] = assignment
    listed_practice: list[Assignment] = []
    for assignment in assignments.values():
        if not _practice_markable(db, teachers, assignment):
            listed_practice.append(assignment)

    attempt_ids = [a.id for aid in (x.id for x in listed_practice) for a, _t in by_assignment[aid]]
    to_mark: dict[str, int] = {aid: 0 for aid in attempt_ids}
    if attempt_ids:
        for attempt_id, unmarked in (
            db.query(AttemptAnswer.attempt_id, func.sum(case((AttemptAnswer.manual_score.is_(None), 1), else_=0)))
            .filter(
                AttemptAnswer.attempt_id.in_(attempt_ids),
                AttemptAnswer.auto_score.is_(None),
                or_(AttemptAnswer.grading_note.is_(None), AttemptAnswer.grading_note != learning_service.WITHDRAWN),
            )
            .group_by(AttemptAnswer.attempt_id)
        ):
            to_mark[attempt_id] = int(unmarked or 0)
    student_ids = {t.student_id for aid in (x.id for x in listed_practice) for _a, t in by_assignment[aid]}
    students = {
        s.id: (s, u)
        for s, u in db.query(Student, User).join(User, User.id == Student.user_id).filter(Student.id.in_(student_ids))
    } if student_ids else {}

    # --- mock papers ---------------------------------------------------------------------------
    waiting = and_(
        MockPaperSitting.status == "SUBMITTED",
        MockPaperAnswer.counted.is_(True),
        MockPaperAnswer.auto_score.is_(None),
        MockPaperAnswer.manual_score.is_(None),
    )
    paper_rows = (
        db.query(
            MockPaper,
            func.count(func.distinct(MockPaperSitting.id)),
            func.count(MockPaperAnswer.id),
            func.min(MockPaperSitting.submitted_at),
        )
        .join(MockPaperSitting, MockPaperSitting.paper_id == MockPaper.id)
        .join(MockPaperAnswer, MockPaperAnswer.sitting_id == MockPaperSitting.id)
        .filter(MockPaper.school_id == school_id, MockPaper.status == "APPROVED", waiting)
        .group_by(MockPaper.id)
        .all()
    )
    listed_papers = [row for row in paper_rows if not _paper_markable(db, teachers, row[0])]

    # --- rows ----------------------------------------------------------------------------------
    maker_ids = {a.assigned_by_user_id for a in listed_practice if a.assigned_by_user_id}
    maker_ids |= {p.created_by_user_id for p, *_ in listed_papers if p.created_by_user_id}
    users = {u.id: u for u in db.query(User).filter(User.id.in_(maker_ids))} if maker_ids else {}
    teacher_rows = {t.user_id: t for t in db.query(Teacher).filter(Teacher.user_id.in_(maker_ids))} if maker_ids else {}
    triples = {practice_access_service.assignment_scope(a) for a in listed_practice} - {None}
    triples |= {(p.class_level_id, p.section, p.board_course_id) for p, *_ in listed_papers}
    labels = _labels(db, triples)

    for assignment in listed_practice:
        scope = practice_access_service.assignment_scope(assignment)
        maker = users.get(assignment.assigned_by_user_id)
        attempts = []
        waiting_students = {target.student_id for _attempt, target in by_assignment[assignment.id]}
        for attempt, target in by_assignment[assignment.id]:
            student, user = students.get(target.student_id, (None, None))
            attempts.append({
                "attemptId": attempt.id,
                "student": user.full_name if user else None,
                "studentCode": student.student_code if student else None,
                "submittedAt": _iso(attempt.submitted_at),
                "answersToMark": to_mark.get(attempt.id, 0),
            })
        activity = assignment.learning_activity
        items.append({
            "kind": "PRACTICE",
            "id": assignment.id,
            "sectionKey": "|".join(scope) if scope else None,
            "sectionLabel": labels.get(scope) if scope else None,
            "title": activity.title if activity else None,
            "setOn": _iso(assignment.created_at),
            "setBy": _set_by(assignment.reason, assignment.assigned_by_user_id, users, teacher_rows),
            "reason": _reason(
                scoped=scope is not None, created_at=assignment.created_at,
                year_start=year_start, maker_is_teacher=bool(maker and maker.role == "TEACHER"),
            ),
            "studentsWaiting": len(waiting_students),
            "answersWaiting": sum(a["answersToMark"] for a in attempts),
            "oldestHandIn": attempts[0]["submittedAt"] if attempts else None,
            "attempts": attempts,
        })
    for paper, sittings, answers, oldest in listed_papers:
        triple = (paper.class_level_id, paper.section, paper.board_course_id)
        items.append({
            "kind": "MOCK_PAPER",
            "id": paper.id,
            "sectionKey": "|".join(triple),
            "sectionLabel": labels.get(triple),
            "title": paper.title,
            "setOn": _iso(paper.created_at),
            "setBy": _set_by(None, paper.created_by_user_id, users, teacher_rows),
            "reason": _reason(scoped=True, created_at=paper.created_at, year_start=year_start, maker_is_teacher=True),
            "studentsWaiting": int(sittings),
            "answersWaiting": int(answers),
            "oldestHandIn": _iso(oldest),
            "attempts": [],
        })

    items.sort(key=lambda i: (i["sectionLabel"] is None, i["sectionLabel"] or "", i["oldestHandIn"] or "", i["title"] or ""))
    return {
        "yearStart": year_start.isoformat(),
        "items": items,
        "answersWaiting": sum(i["answersWaiting"] for i in items),
    }


def earlier_waiting_by_section(db: Session, school_id: str) -> dict[str, int]:
    """Section key -> pieces of work set before this school year (practice
    sets and mock papers) with a written answer still waiting for a mark.

    For the change and deactivate dialogs (NEW-P4-4, advisor REVIEW): after
    a class changes hands or ends, no new teacher can mark last year's work,
    so all of it is on Unassigned Marking -- whether it is already (its
    teacher left earlier) or will be (the teacher who kept the class and can
    mark it today is the one leaving). waiting_counts covers this year's.
    The caller has handed in timed-out sittings (waiting_counts does)."""
    from app.services.teacher_assignment_service import _IndiaDate

    year_start = teacher_assignment_service.school_year_start(db, school_id)
    out: dict[str, int] = defaultdict(int)
    practice = (
        db.query(Assignment.class_level_id, Assignment.section, Assignment.board_course_id, Assignment.id)
        .join(AssignmentTarget, AssignmentTarget.assignment_id == Assignment.id)
        .join(Attempt, Attempt.assignment_target_id == AssignmentTarget.id)
        .join(Evaluation, Evaluation.attempt_id == Attempt.id)
        .filter(
            Evaluation.review_status == "PENDING_REVIEW",
            Assignment.school_id == school_id,
            Assignment.class_level_id.isnot(None),
            Assignment.section.isnot(None),
            Assignment.board_course_id.isnot(None),
            _IndiaDate(Assignment.created_at) < year_start,
        )
        .distinct()
    )
    for level, section, course, _id in practice:
        out[f"{level}|{section}|{course}"] += 1
    papers = (
        db.query(MockPaper.class_level_id, MockPaper.section, MockPaper.board_course_id, MockPaper.id)
        .join(MockPaperSitting, MockPaperSitting.paper_id == MockPaper.id)
        .join(MockPaperAnswer, MockPaperAnswer.sitting_id == MockPaperSitting.id)
        .filter(
            MockPaper.school_id == school_id,
            MockPaper.status == "APPROVED",
            MockPaperSitting.status == "SUBMITTED",
            MockPaperAnswer.counted.is_(True),
            MockPaperAnswer.auto_score.is_(None),
            MockPaperAnswer.manual_score.is_(None),
            _IndiaDate(MockPaper.created_at) < year_start,
        )
        .distinct()
    )
    for level, section, course, _id in papers:
        out[f"{level}|{section}|{course}"] += 1
    return dict(out)
