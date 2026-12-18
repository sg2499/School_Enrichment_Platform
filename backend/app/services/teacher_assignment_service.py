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

  teaches_now_this_year / teaches_now_this_year_clause -- the second way a
    teacher reads a record (#277, Phase 4 Batch 7, 10 Dec 2026): they teach
    that exact (class_level, section, board_course) NOW and the record was
    created on or after the start of the current school year
    (school_year_start). So a teacher who takes a class over mid-year sees
    and marks everything set for it this year, including what was set
    before they arrived; a new year's teacher does not see last year's
    children's answers; and a teacher who keeps a class year after year
    still sees their own past years through their own windows above.
    Shailesh, 10 Dec 2026. Used by practice (practice_access_service) and
    mock papers (mock_results_service.readable_papers_clause) alike.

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

from sqlalchemy import Date, and_, exists, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.sql.functions import FunctionElement

from app.core.errors import api_error
from app.models import AcademicYear, BoardCourse, ClassLevel, School, Teacher, TeacherSectionAssignment

IST = timezone(timedelta(hours=5, minutes=30))


def today_in_india() -> date:
    """Today's date where the schools are. Every teacher-assignment date
    (start, end, transfer) is an India date, as the setup import stamps it
    (#278, 7 Dec 2026): checked against UTC, "today" was refused as "in the
    future" between midnight and 05:30 IST."""
    return datetime.now(IST).date()


def school_year_start(db: Session, school_id: str | None, today: date | None = None) -> date:
    """The first day of the school's current school year (#277, 10 Dec 2026).

    The school's own year (Assessment Schemes, AcademicYear) when today falls
    inside its dates -- the one marked current first, if several do;
    otherwise 1 April, when Indian schools begin the session: this year's
    on or after 1 April, last year's before it.

    A year's dates are trusted, not its "current" mark alone: a school that
    never rolls the year over would otherwise go on showing last year's
    children's work to next year's teacher, and one that marks next year
    current early would hide this year's work from a mid-year takeover."""
    day = today or today_in_india()
    if school_id:
        year = (
            db.query(AcademicYear.start_date)
            .filter(
                AcademicYear.school_id == school_id,
                AcademicYear.start_date <= day,
                AcademicYear.end_date >= day,
            )
            .order_by(AcademicYear.is_current.desc(), AcademicYear.start_date.desc())
            .first()
        )
        if year is not None and year[0] is not None:
            return year[0]
    return date(day.year if day.month >= 4 else day.year - 1, 4, 1)


FUTURE_DATE_MESSAGE = "This date can't be in the future. Changes take effect from today or an earlier date."
STALE_MESSAGE = "One of these classes has changed since this page loaded. Reload to see who teaches what now."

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


def _course_on_school_board(db: Session, school_id: str, course: BoardCourse) -> bool:
    """The subject is on the school's board (the board family rule every
    admin read uses, school_scope.school_board_ids). A school with no board
    set is not limited, as there."""
    from app.api.school_scope import school_board_ids

    allowed = school_board_ids(db, db.get(School, school_id))
    return allowed is None or course.board_id in allowed


def _last_end_date(
    db: Session, *, school_id: str, class_level_id: str, section: str, board_course_id: str
) -> date | None:
    return (
        db.query(func.max(TeacherSectionAssignment.end_date))
        .filter(
            TeacherSectionAssignment.school_id == school_id,
            TeacherSectionAssignment.class_level_id == class_level_id,
            TeacherSectionAssignment.section == section,
            TeacherSectionAssignment.board_course_id == board_course_id,
            # A class that ended on its own start day (one that never began,
            # #273) gave no one anything to read, so it holds no one back.
            TeacherSectionAssignment.end_date > TeacherSectionAssignment.start_date,
        )
        .scalar()
    )


def _day(value: date) -> str:
    """"7 Dec 2026", as dates are written on every Krama screen."""
    return f"{value.day} {value.strftime('%b %Y')}"


class AssignmentRefused(Exception):
    """A class can't be given to this teacher: one of add_assignment's checks
    (#294, Phase 6 Batch 3a). Each refusal carries what Assign answers --
    status, code and the admin's sentence -- so the route says exactly what
    it said before the checks moved here, and the setup import can answer in
    its own words instead."""

    status = 400
    code = "VALIDATION_ERROR"
    message = ""

    def __init__(self, message: str | None = None):
        if message is not None:
            self.message = message
        super().__init__(self.message)


class SectionMissing(AssignmentRefused):
    status, code, message = 422, "VALIDATION_ERROR", "Section is required."


class TeacherNotFound(AssignmentRefused):
    status, code, message = 404, "NOT_FOUND", "That teacher couldn't be found in this school."


class TeacherInactive(AssignmentRefused):
    status, code = 400, "TEACHER_INACTIVE"
    message = "This teacher's account is inactive. Reactivate it before assigning them a class."


class ClassNotFound(AssignmentRefused):
    status, code, message = 404, "NOT_FOUND", "That class couldn't be found."


class CourseNotFound(AssignmentRefused):
    # One sentence for a made-up subject, another class's subject and
    # another board's subject: none of them can be taught in this section.
    status, code, message = 404, "NOT_FOUND", "That subject couldn't be found for this board and class."


class StartInFuture(AssignmentRefused):
    status, code, message = 422, "INVALID_START_DATE", FUTURE_DATE_MESSAGE


class StartBeforePreviousEnd(AssignmentRefused):
    status, code = 422, "INVALID_START_DATE"

    def __init__(self, previous_end: date):
        self.previous_end = previous_end
        super().__init__(
            f"This class's previous teacher taught it until {_day(previous_end)}, so the new teacher can start on that date or later."
        )


class SectionAlreadyTaught(AssignmentRefused):
    """Another teacher holds the section now. `at_flush`: the one-teacher
    index refused the row (another request opened the section after the
    look-up), so the session must be rolled back before anything else."""

    status, code, message = 409, "SECTION_ALREADY_ASSIGNED", SECTION_TAKEN_MESSAGE

    def __init__(self, *, at_flush: bool = False):
        self.at_flush = at_flush
        super().__init__()


def last_end_date(
    db: Session, *, school_id: str, class_level_id: str, section: str, board_course_id: str
) -> date | None:
    """The day this class's previous teacher stopped teaching it, or None. A
    new teacher can't start before it: read access follows the dates, and an
    earlier start would hand them the previous teacher's period too. Used by
    Assign (add_assignment) and by the setup check (make_plan)."""
    return _last_end_date(
        db, school_id=school_id, class_level_id=class_level_id, section=section, board_course_id=board_course_id
    )


def add_assignment(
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
    """Gives a teacher a class, after every check: the one rule for Assign
    and the School Setup import (#294, Phase 6 Batch 3a). Raises an
    AssignmentRefused and never rolls back: Assign turns a refusal into its
    HTTP answer (assign_teacher_to_section), and the import rolls the whole
    workbook back and answers in its own words. The row is flushed, not
    committed; the caller audits and commits."""
    section = normal_section(section)
    if not section:
        raise SectionMissing()

    lock_school_assignments(db, school_id)
    teacher = db.get(Teacher, teacher_id)
    if not teacher or teacher.school_id != school_id:
        raise TeacherNotFound()
    if not teacher.is_active:
        raise TeacherInactive()
    if not db.get(ClassLevel, class_level_id):
        raise ClassNotFound()
    course = db.get(BoardCourse, board_course_id)
    if not course or course.class_level_id != class_level_id or not _course_on_school_board(db, school_id, course):
        raise CourseNotFound()
    if start_date > today_in_india():
        raise StartInFuture()

    existing = _active_assignment(
        db,
        school_id=school_id,
        class_level_id=class_level_id,
        section=section,
        board_course_id=board_course_id,
    )
    if existing:
        raise SectionAlreadyTaught()
    previous_end = last_end_date(
        db, school_id=school_id, class_level_id=class_level_id, section=section, board_course_id=board_course_id
    )
    if previous_end is not None and start_date < previous_end:
        raise StartBeforePreviousEnd(previous_end)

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
    # (#275): another request opened the section after the look-up above.
    # No savepoint (R3-7, 4 Dec 2026): on SQLite one opened before any write
    # commits when released, so a later failure could not undo the row.
    db.add(assignment)
    try:
        db.flush()
    except IntegrityError:
        raise SectionAlreadyTaught(at_flush=True) from None
    return assignment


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
    """Assign: add_assignment, with each refusal answered as before. A clash
    at the flush rolls the whole request back first, as it always has."""
    try:
        return add_assignment(
            db,
            school_id=school_id,
            teacher_id=teacher_id,
            class_level_id=class_level_id,
            section=section,
            board_course_id=board_course_id,
            start_date=start_date,
            admin_user_id=admin_user_id,
        )
    except AssignmentRefused as refusal:
        if isinstance(refusal, SectionAlreadyTaught) and refusal.at_flush:
            db.rollback()
        api_error(refusal.status, refusal.code, refusal.message)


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
    if transfer_date > today_in_india():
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


def end_assignment(db: Session, *, assignment: TeacherSectionAssignment, end_date: date) -> TeacherSectionAssignment:
    """Ends a class with no successor: the section has no teacher until one
    is assigned (#276). Read access follows the dates, as for a transfer.
    Under the school lock and re-read, like transfer_teacher. The caller
    audits and commits."""
    lock_school_assignments(db, assignment.school_id)
    db.refresh(assignment)
    if assignment.end_date is not None:
        api_error(409, "ASSIGNMENT_ALREADY_ENDED", "This teaching assignment has already ended.")
    today = today_in_india()
    if end_date > today:
        api_error(422, "INVALID_END_DATE", FUTURE_DATE_MESSAGE)
    if assignment.start_date > today:
        # A class set before Phase 4 to start on a later date has not begun:
        # it ends on its own start, an empty window, as a deactivation ends it
        # (end_assignments_for_teacher).
        end_date = assignment.start_date
    elif end_date < assignment.start_date:
        api_error(422, "INVALID_END_DATE", "The end date can't be earlier than the date this teacher started.")
    assignment.end_date = end_date
    db.flush()
    return assignment


def transfer_many(
    db: Session,
    *,
    school_id: str,
    assignment_ids: list[str],
    new_teacher_id: str,
    transfer_date: date,
    admin_user_id: str | None,
) -> list[tuple[TeacherSectionAssignment, TeacherSectionAssignment]]:
    """Moves several classes of one school to one teacher on one date, all
    or nothing (#276). Each class goes through transfer_teacher's own checks;
    any refusal raises, and the caller's rollback undoes the ones already
    moved. A class that has ended since the page loaded answers STALE."""
    ids = list(dict.fromkeys(assignment_ids))
    if not ids:
        api_error(422, "VALIDATION_ERROR", "Choose at least one class to move.")
    lock_school_assignments(db, school_id)
    rows = (
        db.query(TeacherSectionAssignment)
        .filter(TeacherSectionAssignment.id.in_(ids), TeacherSectionAssignment.school_id == school_id)
        .all()
    )
    if len(rows) != len(ids) or any(r.end_date is not None for r in rows):
        api_error(409, "ASSIGNMENTS_CHANGED", STALE_MESSAGE)
    if any(r.teacher_id == new_teacher_id for r in rows):
        api_error(400, "SAME_TEACHER", "This teacher already teaches one of the classes chosen. Untick it and try again.")
    moved = []
    for row in sorted(rows, key=lambda r: r.id):
        moved.append(
            transfer_teacher(
                db, assignment=row, new_teacher_id=new_teacher_id, transfer_date=transfer_date, admin_user_id=admin_user_id
            )
        )
    db.flush()
    return moved


def waiting_counts(db: Session, row: TeacherSectionAssignment) -> tuple[int, int]:
    """(practice attempts waiting for a teacher's review, handed-in mock
    papers with a written answer not yet marked) in this class, within its
    own school (class levels and courses are shared by every school on a
    board, #273), set this school year: what the class's next teacher will
    mark (#277). Last year's unmarked work is not theirs to open.

    Hands in the class's timed-out mock sittings first, as opening a
    paper's Marking does, so a paper nobody has opened since is counted
    (NEW-P44-1, 14 Dec 2026). The routes that call this commit it, or roll
    it back with a refusal; either way the count is right."""
    from app.services import mock_sitting_service

    mock_sitting_service.settle_timed_out(
        db, school_id=row.school_id, class_level_id=row.class_level_id, section=row.section,
        board_course_id=row.board_course_id,
    )
    year_start = school_year_start(db, row.school_id)
    from app.models import (
        Assignment,
        AssignmentTarget,
        Attempt,
        Evaluation,
        MockPaper,
        MockPaperAnswer,
        MockPaperSitting,
    )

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
            _IndiaDate(Assignment.created_at) >= year_start,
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
            _IndiaDate(MockPaper.created_at) >= year_start,
            MockPaperAnswer.counted.is_(True),
            MockPaperAnswer.auto_score.is_(None),
            MockPaperAnswer.manual_score.is_(None),
        )
        .scalar()
        or 0
    )
    return practice, papers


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
    rows = (
        db.query(TeacherSectionAssignment)
        .filter(TeacherSectionAssignment.teacher_id == teacher.id, TeacherSectionAssignment.end_date.is_(None))
        .all()
    )
    out = []
    gaps: dict[str, int] | None = None
    for row in rows:
        practice, papers = waiting_counts(db, row)
        if gaps is None:
            from app.services import marking_gap_service

            gaps = marking_gap_service.earlier_waiting_by_section(db, teacher.school_id)
        key = f"{row.class_level_id}|{row.section}|{row.board_course_id}"
        out.append({
            "id": row.id, "label": section_label(row), "waitingPractice": practice, "waitingPapers": papers,
            # NEW-P4-4: last school year's work still waiting in this class,
            # which only an admin marks (Unassigned Marking) once it ends.
            "withoutTeacher": gaps.get(key, 0),
        })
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
    day = today or today_in_india()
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


def india_date(value: datetime | date) -> date:
    """The India date of a moment (#278, 7 Dec 2026). Teaching windows start
    and end on India dates, so a record is placed in one by its India date:
    work set at 01:00 IST on a teacher's first day is theirs, though it is
    still the day before in UTC. A naive datetime is UTC, as stored."""
    if not isinstance(value, datetime):
        return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(IST).date()


class _IndiaDate(FunctionElement):
    """SQL twin of india_date() for a timestamp column."""

    type = Date()
    inherit_cache = True


@compiles(_IndiaDate)
def _india_date_sqlite(element, compiler, **kw):
    # SQLite keeps timestamps as UTC text; shift by India's fixed offset.
    return "date(%s, '+330 minutes')" % compiler.process(element.clauses, **kw)


@compiles(_IndiaDate, "postgresql")
def _india_date_postgres(element, compiler, **kw):
    return "CAST((%s AT TIME ZONE 'Asia/Kolkata') AS DATE)" % compiler.process(element.clauses, **kw)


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
    record_date = india_date(record_created_at)
    return any(
        record_date >= start_date and (end_date is None or record_date < end_date)
        for start_date, end_date in windows
    )


def teaches_now_this_year(
    db: Session,
    *,
    teacher_id: str,
    class_level_id: str,
    section: str,
    board_course_id: str,
    record_created_at: datetime | date,
    year_start: date,
) -> bool:
    """The teacher teaches this exact triple now, and the record was created
    in the current school year (see the module docstring, #277)."""
    if india_date(record_created_at) < year_start:
        return False
    return teacher_may_currently_act_on(
        db, teacher_id=teacher_id, class_level_id=class_level_id, section=section, board_course_id=board_course_id
    )


def teaches_now_this_year_clause(
    *, teacher_id: str, class_level_id_col, section_col, board_course_id_col, created_at_col, year_start: date
):
    """SQL twin of teaches_now_this_year, for list queries. Compares the
    India date of created_at, as readable_record_window_clause does."""
    tsa = TeacherSectionAssignment
    teaches_now = exists().where(
        tsa.teacher_id == teacher_id,
        tsa.end_date.is_(None),
        tsa.class_level_id == class_level_id_col,
        tsa.section == section_col,
        tsa.board_course_id == board_course_id_col,
    )
    return and_(teaches_now, _IndiaDate(created_at_col) >= year_start)


def readable_record_window_clause(*, teacher_id: str, class_level_id_col, section_col, board_course_id_col, created_at_col):
    """SQL twin of teacher_may_read_record: an EXISTS that is true for a row
    whose (class_level, section, board_course) and creation DATE fall inside
    any window -- current or ended -- this teacher ever held for that exact
    triple. Start date inclusive, end date exclusive, same as the Python
    version: a record created ON a teacher's end_date belongs to the
    incoming teacher, whose window starts that same day.

    Compares the India date of created_at (#278, 7 Dec 2026) -- exactly
    what the Python version does with india_date() -- rather than the raw
    timestamp against the date column. The
    raw comparison is equivalent on Postgres, but on SQLite (tests, local
    dev) a timestamp is an ISO string that can never equal a bare date
    string, so the inclusive/exclusive edges would silently stop being
    distinguishable. _IndiaDate compiles to date(..., '+330 minutes') on
    SQLite and AT TIME ZONE 'Asia/Kolkata' on Postgres. The
    filter only ever runs inside an EXISTS over teacher_section_assignments
    (a handful of rows per teacher), so losing an index on created_at here
    costs nothing."""
    tsa = TeacherSectionAssignment
    return exists().where(
        tsa.teacher_id == teacher_id,
        tsa.class_level_id == class_level_id_col,
        tsa.section == section_col,
        tsa.board_course_id == board_course_id_col,
        _IndiaDate(created_at_col) >= tsa.start_date,
        or_(tsa.end_date.is_(None), _IndiaDate(created_at_col) < tsa.end_date),
    )
