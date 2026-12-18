"""What a student's section move does to their open work (A-039, P4-D5; Phase 4 Batch 2, 8 Dec 2026).

A school admin corrects a child's class or section on People
(routes_roster.edit_person). The move takes effect at once, and every reader
that asks "who is in 5B" (the teacher's roster, analytics, standing, report
cards, assessment entry) follows it by itself, because they read the
student's current class and section. Two kinds of work do not follow by
themselves, because they are handed out once, when they are made:

* Practice. learning_service.create_assignment writes one AssignmentTarget
  per child in the section when the set is made. A moved child keeps the old
  section's copies and gets none of the new section's.
* Mock papers. mock_paper_service.approve writes one MockPaperVersion per
  child in the section. A child who joins the section later already gets one
  when they open the paper (ensure_version), so the new section's papers
  need nothing here; the old section's stay on the child's list through the
  version made for them.

So, for a moved child (Shailesh's decision P4-D5, 7 Dec 2026):

* Practice from the old section that they have not started, that is still
  open by its due date in India, and that was set for the whole section,
  comes off their list. Its row holds no work of theirs: it is PENDING with
  no attempt, checked again under a row lock just before it goes.
* Whole-section practice in the new section that is still due (a due date
  of today or later) is added for them, unless they already hold the same
  practice from the old section. A set with no due date never closes, so it
  is not handed to a child who arrives later.
* Overdue practice stays: the scheme already counts it as missed (0), and a
  recorded mark is never rewritten. Started and finished work stays.
  Practice set for chosen children is never added or taken away: it was
  someone's choice of child, not of section.
* An old-section mock paper they have not started, that is still upcoming or
  open, comes off (its questions, made for them alone, were never seen; the
  same as withdrawing a paper). One they started, and any closed paper, stays.

A child created in a section mid-year, by the School Setup import or Add One
Person, is given the same new-section practice as a child moved in (#291,
P6-D6, Phase 6 Batch 3a): open_whole_section_sets, worked out before the
child exists, then give_open_section_practice. Mock papers need nothing, as
above.

Practice records no "whole section or chosen children" flag (#161 stores a
chosen-children set with its section, like any other). A set counts as the
whole section's when every other active child of that section who was on
Krama before the set was made is on it, and there is at least one such
child. A set for chosen children leaves someone out, so it never passes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import exists
from sqlalchemy.orm import Session

from app.models import ClassLevel, Student, User
from app.models.learning import Assignment, AssignmentTarget, Attempt, LearningActivity
from app.models.papers import MockPaper, MockPaperSitting, MockPaperVersion
from app.services import mock_paper_service
from app.services.teacher_assignment_service import IST

SELF_PRACTICE = "SELF_PRACTICE"


@dataclass
class MoveResult:
    practice_removed: int = 0
    practice_added: int = 0
    papers_removed: int = 0


def _due(assignment: Assignment) -> date | None:
    raw = (assignment.due_date or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _is_open(assignment: Assignment, today: date) -> bool:
    """Open by its due date in India: no due date, or due today or later.
    No code ever closes a set (Assignment.status stays ACTIVE), so the due
    date is the only line between open work and work already missed."""
    due = _due(assignment)
    return due is None or due >= today


def _in_section(level: ClassLevel, section: str):
    """The pairing create_assignment targets by: class code and section."""
    return (Student.class_name == level.code) & (Student.section == section)


def _whole_section(db: Session, assignment: Assignment, level: ClassLevel, section: str, *, school_id: str,
                   leaving_out: str | None) -> bool:
    """Was this set given to the whole section? See the module docstring."""
    earlier = (
        db.query(Student.id)
        .join(User, User.id == Student.user_id)
        .filter(
            Student.school_id == school_id,
            Student.is_active.is_(True),
            _in_section(level, section),
            User.created_at <= assignment.created_at,
        )
    )
    if leaving_out is not None:
        earlier = earlier.filter(Student.id != leaving_out)
    if earlier.first() is None:
        return False
    missing = earlier.filter(
        ~exists().where(AssignmentTarget.assignment_id == assignment.id, AssignmentTarget.student_id == Student.id)
    )
    return missing.first() is None


def _section_sets(db: Session, school_id: str, level: ClassLevel, section: str):
    return (
        db.query(Assignment)
        .filter(
            Assignment.school_id == school_id,
            Assignment.class_level_id == level.id,
            Assignment.section == section,
            Assignment.status == "ACTIVE",
            Assignment.reason != SELF_PRACTICE,
        )
        .order_by(Assignment.created_at)
        .all()
    )


def _take_old_practice_off(db: Session, student: Student, level: ClassLevel, section: str, today: date) -> int:
    """Old-section practice that comes off the child's list (still in the old
    section, so `leaving_out` keeps the child out of the whole-section test)."""
    candidates = []
    for assignment in _section_sets(db, student.school_id, level, section):
        if not _is_open(assignment, today):
            continue
        target = (
            db.query(AssignmentTarget.id)
            .filter(AssignmentTarget.assignment_id == assignment.id, AssignmentTarget.student_id == student.id)
            .first()
        )
        if target is None:
            continue
        if _whole_section(db, assignment, level, section, school_id=student.school_id, leaving_out=student.id):
            candidates.append(target.id)
    if not candidates:
        return 0
    # The rows are locked, then checked again. A child pressing Start now is
    # writing an attempt that points at the row; on Postgres the lock waits
    # for that write, and the check below then sees the attempt and the
    # IN_PROGRESS status and leaves the row alone. A row with an attempt
    # would take the child's work with it (attempts cascade on delete).
    removed = 0
    for target in (
        db.query(AssignmentTarget).filter(AssignmentTarget.id.in_(candidates)).with_for_update().all()
    ):
        db.refresh(target)
        if target.status != "PENDING":
            continue
        if db.query(Attempt.id).filter(Attempt.assignment_target_id == target.id).first() is not None:
            continue
        db.delete(target)
        removed += 1
    db.flush()
    return removed


def _still_due(assignment: Assignment, today: date) -> bool:
    """Due today or later. A set with no due date never closes (a teacher may
    leave it blank, and nothing closes a set), so it is not handed to a child
    who arrives later: months of old sets would land on their list, and the
    scheme would count each as missing until done."""
    due = _due(assignment)
    return due is not None and due >= today


def open_whole_section_sets(
    db: Session, school_id: str, level: ClassLevel, section: str, today: date, *, leaving_out: str | None = None
) -> list[Assignment]:
    """The section's practice a child arriving now is given: set for the
    whole section, its activity published, still due (today or later), and
    not self-practice. The one rule for a child moved in (P4-D5) and a child
    created in it, by the import or Add One Person (#291, Phase 6 Batch 3a).

    For a child created in the section, call this BEFORE the child is
    created, so they never count in the whole-section test."""
    out: list[Assignment] = []
    for assignment in _section_sets(db, school_id, level, section):
        if not _still_due(assignment, today):
            continue
        activity = db.get(LearningActivity, assignment.learning_activity_id)
        if activity is None or activity.status != "PUBLISHED":
            continue
        if not _whole_section(db, assignment, level, section, school_id=school_id, leaving_out=leaving_out):
            continue
        out.append(assignment)
    return out


def give_open_section_practice(db: Session, student: Student, sets: list[Assignment]) -> int:
    """Gives a child just created in a section the sets open_whole_section_sets
    found there (#291), in the caller's transaction. A new child holds no
    practice yet, so each set is one new row. A deactivated child is given
    none, as create_assignment never targets one. Returns how many."""
    if not student.is_active or not sets:
        return 0
    for assignment in sets:
        db.add(AssignmentTarget(assignment_id=assignment.id, student_id=student.id))
    db.flush()
    return len(sets)


def _add_new_practice(db: Session, student: Student, level: ClassLevel, section: str, today: date) -> int:
    # The same practice can be set for both sections (the duplicate guard is
    # per section). A child who still holds a copy of it -- started, done, or
    # missed and counted -- is not given a second: it would read Not Started,
    # and a missed 0 would turn back into "still open" in the scheme.
    held = {
        activity_id
        for (activity_id,) in db.query(Assignment.learning_activity_id)
        .join(AssignmentTarget, AssignmentTarget.assignment_id == Assignment.id)
        .filter(AssignmentTarget.student_id == student.id)
    }
    added = 0
    for assignment in open_whole_section_sets(
        db, student.school_id, level, section, today, leaving_out=student.id
    ):
        if assignment.learning_activity_id in held:
            continue
        already = (
            db.query(AssignmentTarget.id)
            .filter(AssignmentTarget.assignment_id == assignment.id, AssignmentTarget.student_id == student.id)
            .first()
        )
        if already is not None:
            continue
        db.add(AssignmentTarget(assignment_id=assignment.id, student_id=student.id))
        added += 1
    db.flush()
    return added


def _take_old_papers_off(db: Session, student: Student, level: ClassLevel, section: str, now: datetime) -> int:
    paper_ids = [
        pid
        for (pid,) in db.query(MockPaper.id)
        .join(MockPaperVersion, MockPaperVersion.paper_id == MockPaper.id)
        .filter(
            MockPaperVersion.student_id == student.id,
            MockPaper.school_id == student.school_id,
            MockPaper.class_level_id == level.id,
            MockPaper.section == section,
            MockPaper.status == "APPROVED",
        )
        .order_by(MockPaper.id)
    ]
    removed = 0
    for paper_id in paper_ids:
        # The lock mock_sitting_service.start takes before it writes a
        # sitting: a child starting this paper now either finishes first
        # (and the sitting below keeps the paper) or waits for the move.
        paper = db.query(MockPaper).filter(MockPaper.id == paper_id).with_for_update().one()
        if mock_paper_service.status_of(paper, now) not in ("SCHEDULED", "OPEN"):
            continue
        if db.query(MockPaperSitting.id).filter_by(paper_id=paper.id, student_id=student.id).first() is not None:
            continue
        removed += mock_paper_service.remove_unstarted_version(db, paper, student)
    return removed


def move_open_work(
    db: Session,
    student: Student,
    *,
    old_level: ClassLevel | None,
    old_section: str | None,
    new_level: ClassLevel,
    new_section: str,
    now: datetime | None = None,
) -> MoveResult:
    """Called with the student still in the old section (nothing on the
    Student row changed yet), in the caller's transaction."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(IST).date()
    result = MoveResult()
    if old_level is not None and old_section:
        result.practice_removed = _take_old_practice_off(db, student, old_level, old_section, today)
        result.papers_removed = _take_old_papers_off(db, student, old_level, old_section, now)
    if student.is_active:
        # A set never targets a deactivated child (create_assignment), so a
        # deactivated child moved on paper is given none either.
        result.practice_added = _add_new_practice(db, student, new_level, new_section, today)
    return result
