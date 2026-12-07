"""Service layer for TeacherSectionAssignment: assigning/transferring a
teacher's ownership of a (class_level, section, board_course) and computing
what a teacher may currently act on vs. historically read.

See app/models/teacher_assignment.py's module docstring for the full "why"
this table exists. Two access checks live here, and every future endpoint
that scopes a teacher's practice/results data should call one of them
rather than re-deriving the logic:

  teacher_may_currently_act_on -- gates WRITE actions (assign practice,
    grant an extra attempt, ...). Only today's designated teacher for a
    section/subject may act on it -- never a since-transferred one.

  teacher_may_read_record -- gates READ access to one historical record
    (an Assignment/AssignmentTarget/Attempt) tied to a section/subject.
    True if the record's creation time falls inside ANY window -- current
    or already-ended -- the teacher ever held for that exact
    (class_level, section, board_course). Implements Shailesh's 20 Aug 2026
    answer verbatim: an outgoing teacher keeps read access to what happened
    on their watch, and gains no visibility into anything created after
    their end_date.

  readable_record_window_clause -- the same rule as teacher_may_read_record,
    expressed as a SQL EXISTS clause so a paginated list endpoint can filter
    a whole result set by it in the database instead of loading every row
    and calling teacher_may_read_record per row. The two MUST stay in step;
    test_practice_tracker.py checks them against each other on the
    boundary cases (start date inclusive, end date exclusive).

ADMIN/SUPER_ADMIN bypass both checks entirely at the route layer -- they
are not filtered by this module at all, matching every other
admin-vs-teacher scoping split already in this codebase (see
routes_curriculum_admin.py's _resolve_school_id docstring).
"""
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import exists, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import api_error
from app.models import BoardCourse, ClassLevel, School, Teacher, TeacherSectionAssignment

IST = timezone(timedelta(hours=5, minutes=30))

SECTION_TAKEN_MESSAGE = (
    "This section and subject already have a teacher. Use Transfer to hand the class to someone else."
)


def lock_school_assignments(db: Session, school_id: str) -> None:
    """Holds the school's row until the caller commits, so that giving out
    sections (assign, the setup import) and ending them (deactivating a
    teacher) never interleave for one school: a section assigned between
    "these are the sections" and "end them" would otherwise survive the
    deactivation and freeze again (#273). The setup import already locks
    the same row for its own reasons. A no-op on SQLite. A school id that
    does not exist locks nothing; the caller's own checks answer it."""
    db.query(School.id).filter(School.id == school_id).with_for_update().first()


def normal_section(section: str | None) -> str:
    """A section as it is stored: trimmed and upper case, as the setup
    import has always stored it (#275). "a" and "A" are one section."""
    return (section or "").strip().upper()


def _active_assignment(
    db: Session, *, school_id: str, class_level_id: str, section: str, board_course_id: str
) -> TeacherSectionAssignment | None:
    return (
        db.query(TeacherSectionAssignment)
        .filter(
            TeacherSectionAssignment.school_id == school_id,
            TeacherSectionAssignment.class_level_id == class_level_id,
            TeacherSectionAssignment.section == section,
            TeacherSectionAssignment.board_course_id == board_course_id,
            TeacherSectionAssignment.end_date.is_(None),
        )
        .first()
    )


def assign_teacher_to_section(
    db: Session,
    *,
    school_id: str,
    teacher_id: str,
    class_level_id: str,
    section: str,
    board_course_id: str,
    start_date: date,
    admin_user_id: str | None,
) -> TeacherSectionAssignment:
    section = normal_section(section)
    if not section:
        api_error(422, "VALIDATION_ERROR", "Section is required.")

    lock_school_assignments(db, school_id)
    teacher = db.get(Teacher, teacher_id)
    if not teacher or teacher.school_id != school_id:
        api_error(404, "NOT_FOUND", "That teacher couldn't be found in this school.")
    if not teacher.is_active:
        api_error(400, "TEACHER_INACTIVE", "This teacher's account is inactive. Reactivate it before assigning them a class.")
    if not db.get(ClassLevel, class_level_id):
        api_error(404, "NOT_FOUND", "That class couldn't be found.")
    if not db.get(BoardCourse, board_course_id):
        api_error(404, "NOT_FOUND", "That subject couldn't be found for this board and class.")

    existing = _active_assignment(
        db,
        school_id=school_id,
        class_level_id=class_level_id,
        section=section,
        board_course_id=board_course_id,
    )
    if existing:
        api_error(409, "SECTION_ALREADY_ASSIGNED", SECTION_TAKEN_MESSAGE)

    assignment = TeacherSectionAssignment(
        school_id=school_id,
        teacher_id=teacher_id,
        class_level_id=class_level_id,
        section=section,
        board_course_id=board_course_id,
        start_date=start_date,
        created_by_user_id=admin_user_id,
    )
    # A unique violation on this flush can only be the one-teacher index
    # (#275): another request opened the section after the look-up above. It
    # gets the same sentence, and the whole request is rolled back. No
    # savepoint (R3-7, 4 Dec 2026): on SQLite one opened before any write
    # commits when released, so a later failure could not undo the row.
    db.add(assignment)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        api_error(409, "SECTION_ALREADY_ASSIGNED", SECTION_TAKEN_MESSAGE)
    return assignment


def transfer_teacher(
    db: Session,
    *,
    assignment: TeacherSectionAssignment,
    new_teacher_id: str,
    transfer_date: date,
    admin_user_id: str | None,
) -> tuple[TeacherSectionAssignment, TeacherSectionAssignment]:
    """Ends `assignment` on transfer_date and starts a brand new row for the
    incoming teacher on the same date -- never mutates teacher_id in place
    (see the model's module docstring for why that matters for historical
    read access). Both rows are added/updated on `db` but not committed
    here, matching this codebase's atomic-commit-at-the-route convention
    (see audit_service.py's own docstring) -- the caller commits once,
    alongside its own audit log entry.

    Deliberately does not support scheduling a transfer for a future date --
    "transfer_date" always takes effect immediately (today or backdated to
    correct a mistake), never ahead of time. A future-dated handover is a
    real scenario schools have, but nothing in the current admin UI plan
    schedules one yet, so this stays a simple deliberate v1 limitation
    rather than half-built support for it.
    """
    # Under the school lock, and re-read, so two transfers of one class, or a
    # transfer racing a deactivation, answer "already ended" below instead
    # of meeting the one-teacher index (#275) or leaving an inactive holder.
    lock_school_assignments(db, assignment.school_id)
    db.refresh(assignment)
    if assignment.end_date is not None:
        api_error(
            409, "ASSIGNMENT_ALREADY_ENDED", "This teaching assignment has already ended, so it can't be transferred again."
        )
    if transfer_date < assignment.start_date:
        api_error(422, "INVALID_TRANSFER_DATE", "The transfer date can't be earlier than the date this teacher started.")
    if transfer_date > datetime.now(timezone.utc).date():
        api_error(
            422,
            "INVALID_TRANSFER_DATE",
            "The transfer date can't be in the future. Scheduling a transfer ahead of time isn't available yet.",
        )

    new_teacher = db.get(Teacher, new_teacher_id)
    if not new_teacher or new_teacher.school_id != assignment.school_id:
        api_error(404, "NOT_FOUND", "That teacher couldn't be found in this school.")
    if not new_teacher.is_active:
        api_error(400, "TEACHER_INACTIVE", "This teacher's account is inactive. Reactivate it before transferring a class to them.")
    if new_teacher.id == assignment.teacher_id:
        api_error(400, "SAME_TEACHER", "This teacher already teaches this class.")

    assignment.end_date = transfer_date
    # With one open row allowed per section (#275), the old row's end date
    # must reach the database before the new row does. Flushed here so that
    # never depends on the order the unit of work happens to choose.
    db.flush()
    new_assignment = TeacherSectionAssignment(
        school_id=assignment.school_id,
        teacher_id=new_teacher_id,
        class_level_id=assignment.class_level_id,
        section=assignment.section,
        board_course_id=assignment.board_course_id,
        start_date=transfer_date,
        created_by_user_id=admin_user_id,
    )
    db.add(new_assignment)
    return assignment, new_assignment


def section_label(row: TeacherSectionAssignment) -> str:
    """"5A Mathematics": how a school admin names a class taught."""
    level = row.class_level.code if row.class_level else "?"
    course = row.board_course.display_name if row.board_course else "subject"
    return f"{level}{row.section} {course}"


def open_sections_for_teacher(db: Session, teacher: Teacher) -> list[dict]:
    """The classes `teacher` holds now, each with what in it is still
    waiting for marks: practice attempts waiting for a teacher's review, and
    handed-in mock papers with a written answer not yet marked. Counted
    within the teacher's own school only -- class levels and courses are
    shared by every school on a board (#273)."""
    from app.models import Assignment, AssignmentTarget, Attempt, Evaluation, MockPaper, MockPaperAnswer, MockPaperSitting

    rows = (
        db.query(TeacherSectionAssignment)
        .filter(TeacherSectionAssignment.teacher_id == teacher.id, TeacherSectionAssignment.end_date.is_(None))
        .all()
    )
    out = []
    for row in rows:
        practice = (
            db.query(func.count(Attempt.id))
            .join(Evaluation, Evaluation.attempt_id == Attempt.id)
            .join(AssignmentTarget, AssignmentTarget.id == Attempt.assignment_target_id)
            .join(Assignment, Assignment.id == AssignmentTarget.assignment_id)
            .filter(
                Evaluation.review_status == "PENDING_REVIEW",
                Assignment.school_id == row.school_id,
                Assignment.class_level_id == row.class_level_id,
                Assignment.section == row.section,
                Assignment.board_course_id == row.board_course_id,
            )
            .scalar()
            or 0
        )
        papers = (
            db.query(func.count(func.distinct(MockPaperSitting.id)))
            .select_from(MockPaperAnswer)
            .join(MockPaperSitting, MockPaperSitting.id == MockPaperAnswer.sitting_id)
            .join(MockPaper, MockPaper.id == MockPaperSitting.paper_id)
            .filter(
                MockPaperSitting.status == "SUBMITTED",
                MockPaper.withdrawn_at.is_(None),
                MockPaper.school_id == row.school_id,
                MockPaper.class_level_id == row.class_level_id,
                MockPaper.section == row.section,
                MockPaper.board_course_id == row.board_course_id,
                MockPaperAnswer.counted.is_(True),
                MockPaperAnswer.auto_score.is_(None),
                MockPaperAnswer.manual_score.is_(None),
            )
            .scalar()
            or 0
        )
        out.append({"id": row.id, "label": section_label(row), "waitingPractice": practice, "waitingPapers": papers})
    out.sort(key=lambda s: s["label"])
    return out


def end_assignments_for_teacher(
    db: Session, *, teacher: Teacher, assignment_ids: set[str], today: date | None = None
) -> list[TeacherSectionAssignment]:
    """Ends every class `teacher` holds now, on today's date in India (as
    the setup import stamps start dates), leaving each section with no
    teacher until one is assigned (#273). A class whose start date is still
    ahead ends on that start date, never before it.

    `assignment_ids` is the set the admin was shown and confirmed. If the
    open set differs (a class added or ended since), nothing is ended and
    OpenSectionsChanged is raised, so the caller can show the current list
    to confirm instead. The caller holds the school lock
    (lock_school_assignments) and commits."""
    rows = (
        db.query(TeacherSectionAssignment)
        .filter(TeacherSectionAssignment.teacher_id == teacher.id, TeacherSectionAssignment.end_date.is_(None))
        .all()
    )
    if {r.id for r in rows} != set(assignment_ids):
        raise OpenSectionsChanged()
    day = today or datetime.now(IST).date()
    for row in rows:
        row.end_date = max(day, row.start_date)
    db.flush()
    return rows


class OpenSectionsChanged(Exception):
    """The classes a teacher holds are not the ones the admin confirmed."""


def get_current_sections_for_teacher(db: Session, teacher_id: str) -> list[TeacherSectionAssignment]:
    return (
        db.query(TeacherSectionAssignment)
        .filter(TeacherSectionAssignment.teacher_id == teacher_id, TeacherSectionAssignment.end_date.is_(None))
        .all()
    )


def get_all_assignments_for_teacher(db: Session, teacher_id: str) -> list[TeacherSectionAssignment]:
    return (
        db.query(TeacherSectionAssignment)
        .filter(TeacherSectionAssignment.teacher_id == teacher_id)
        .order_by(TeacherSectionAssignment.start_date.desc())
        .all()
    )


def teacher_may_currently_act_on(
    db: Session, *, teacher_id: str, class_level_id: str, section: str, board_course_id: str
) -> bool:
    return (
        db.query(TeacherSectionAssignment.id)
        .filter(
            TeacherSectionAssignment.teacher_id == teacher_id,
            TeacherSectionAssignment.class_level_id == class_level_id,
            TeacherSectionAssignment.section == section,
            TeacherSectionAssignment.board_course_id == board_course_id,
            TeacherSectionAssignment.end_date.is_(None),
        )
        .first()
        is not None
    )


def teacher_may_read_record(
    db: Session,
    *,
    teacher_id: str,
    class_level_id: str,
    section: str,
    board_course_id: str,
    record_created_at: datetime | date,
) -> bool:
    windows = (
        db.query(TeacherSectionAssignment.start_date, TeacherSectionAssignment.end_date)
        .filter(
            TeacherSectionAssignment.teacher_id == teacher_id,
            TeacherSectionAssignment.class_level_id == class_level_id,
            TeacherSectionAssignment.section == section,
            TeacherSectionAssignment.board_course_id == board_course_id,
        )
        .all()
    )
    record_date = record_created_at.date() if isinstance(record_created_at, datetime) else record_created_at
    return any(
        record_date >= start_date and (end_date is None or record_date < end_date)
        for start_date, end_date in windows
    )


def readable_record_window_clause(*, teacher_id: str, class_level_id_col, section_col, board_course_id_col, created_at_col):
    """SQL twin of teacher_may_read_record: an EXISTS that is true for a row
    whose (class_level, section, board_course) and creation DATE fall inside
    any window -- current or ended -- this teacher ever held for that exact
    triple. Start date inclusive, end date exclusive, same as the Python
    version: a record created ON a teacher's end_date belongs to the
    incoming teacher, whose window starts that same day.

    Compares date(created_at) -- exactly what the Python version does with
    `.date()` -- rather than the raw timestamp against the date column. The
    raw comparison is equivalent on Postgres, but on SQLite (tests, local
    dev) a timestamp is an ISO string that can never equal a bare date
    string, so the inclusive/exclusive edges would silently stop being
    distinguishable. date() is a plain function call on both engines. The
    filter only ever runs inside an EXISTS over teacher_section_assignments
    (a handful of rows per teacher), so losing an index on created_at here
    costs nothing."""
    tsa = TeacherSectionAssignment
    return exists().where(
        tsa.teacher_id == teacher_id,
        tsa.class_level_id == class_level_id_col,
        tsa.section == section_col,
        tsa.board_course_id == board_course_id_col,
        func.date(created_at_col) >= tsa.start_date,
        or_(tsa.end_date.is_(None), func.date(created_at_col) < tsa.end_date),
    )
