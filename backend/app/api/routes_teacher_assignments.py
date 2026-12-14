"""Admin-managed teacher <-> section/subject assignment endpoints (Phase 0
of the Practice Overview redesign, 20 Aug 2026).

See app/models/teacher_assignment.py's module docstring for the full "why".
In short: which teacher owns which (class_level, section, board_course) is
entirely an admin decision -- a teacher never self-assigns -- and this file
is the API surface for that decision plus the read-only "what are my
current sections" lookup a teacher's own UI needs.

Authorization mirrors routes_curriculum_admin.py's own split: writes are
ADMIN/SUPER_ADMIN only, scoped to the caller's own school the same way
(_resolve_school_id below wraps app/api/school_scope.py's admin_school,
shared with that file since A-022, 2 Dec 2026).
"""
from datetime import date

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.school_scope import SCHOOL_NOT_FOUND, admin_school
from app.core.errors import api_error
from app.database import get_db
from app.dependencies import get_current_teacher, require_roles
from app.models import Teacher, TeacherSectionAssignment, User
from app.services import marking_gap_service, teacher_assignment_service
from app.services.audit_service import log_audit_event

router = APIRouter(prefix="/api/teacher-assignments", tags=["teacher-assignments"])

ASSIGNMENT_NOT_FOUND = "That teaching assignment couldn't be found."


def _resolve_school_id(
    db: Session, user: User, requested_school_id: str | None, *, not_found_message: str = SCHOOL_NOT_FOUND
) -> str:
    """school_scope.admin_school's rule, shared with every admin route
    (A-022, 2 Dec 2026): ADMIN always acts on their own school (looked up
    server-side, never trusted from client input); SUPER_ADMIN must name a
    school that exists. Another school's id, or a record in another school,
    is the same 404 a made-up id gets."""
    return admin_school(db, user, requested_school_id, not_found_message=not_found_message).id


def _parse_date(value: str, field_name: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        api_error(422, "VALIDATION_ERROR", f"{field_name} must be a date in the form YYYY-MM-DD.")


def _assignment_dict(assignment: TeacherSectionAssignment) -> dict:
    return {
        "id": assignment.id,
        "schoolId": assignment.school_id,
        "teacherId": assignment.teacher_id,
        "teacherName": assignment.teacher.user.full_name if assignment.teacher and assignment.teacher.user else None,
        "classLevelId": assignment.class_level_id,
        "classLevelCode": assignment.class_level.code if assignment.class_level else None,
        "section": assignment.section,
        "boardCourseId": assignment.board_course_id,
        "boardCourseName": assignment.board_course.display_name if assignment.board_course else None,
        "startDate": assignment.start_date.isoformat() if assignment.start_date else None,
        "endDate": assignment.end_date.isoformat() if assignment.end_date else None,
        "isCurrent": assignment.end_date is None,
    }


class AssignTeacherRequest(BaseModel):
    schoolId: str | None = None  # SUPER_ADMIN only -- ADMIN's own school is always used instead
    teacherId: str
    classLevelId: str
    section: str
    boardCourseId: str
    startDate: str


class TransferTeacherRequest(BaseModel):
    newTeacherId: str
    transferDate: str


class EndAssignmentRequest(BaseModel):
    endDate: str


class TransferManyRequest(BaseModel):
    assignmentIds: list[str]
    newTeacherId: str
    transferDate: str


def _own_assignment(db: Session, user: User, assignment_id: str) -> TeacherSectionAssignment:
    """The assignment, if it is in a school this admin may act on. Another
    school's assignment reads exactly like a made-up id (A-022)."""
    assignment = db.get(TeacherSectionAssignment, assignment_id)
    if not assignment:
        api_error(404, "NOT_FOUND", ASSIGNMENT_NOT_FOUND)
    _resolve_school_id(db, user, assignment.school_id, not_found_message=ASSIGNMENT_NOT_FOUND)
    return assignment


@router.post("")
def assign_teacher(
    payload: AssignTeacherRequest,
    request: Request,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    school_id = _resolve_school_id(db, user, payload.schoolId)
    start_date = _parse_date(payload.startDate, "Start date")

    assignment = teacher_assignment_service.assign_teacher_to_section(
        db,
        school_id=school_id,
        teacher_id=payload.teacherId,
        class_level_id=payload.classLevelId,
        section=payload.section,
        board_course_id=payload.boardCourseId,
        start_date=start_date,
        admin_user_id=user.id,
    )
    db.flush()
    log_audit_event(
        db,
        "teacher_assignment.created",
        user_id=user.id,
        request=request,
        details={
            "assignmentId": assignment.id,
            "schoolId": school_id,
            "teacherId": assignment.teacher_id,
            "classLevelId": assignment.class_level_id,
            "section": assignment.section,
            "boardCourseId": assignment.board_course_id,
            "startDate": payload.startDate,
        },
    )
    db.commit()
    db.refresh(assignment)
    return _assignment_dict(assignment)


@router.post("/{assignment_id}/transfer")
def transfer_teacher(
    assignment_id: str,
    payload: TransferTeacherRequest,
    request: Request,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    assignment = db.get(TeacherSectionAssignment, assignment_id)
    if not assignment:
        api_error(404, "NOT_FOUND", ASSIGNMENT_NOT_FOUND)
    # See _resolve_school_id's docstring -- an ADMIN may only touch their
    # own school's assignments; passing the assignment's own school_id as
    # "requested" makes another school's assignment read exactly like a
    # made-up id.
    _resolve_school_id(db, user, assignment.school_id, not_found_message=ASSIGNMENT_NOT_FOUND)

    transfer_date = _parse_date(payload.transferDate, "Transfer date")
    old_teacher_id = assignment.teacher_id
    old_assignment, new_assignment = teacher_assignment_service.transfer_teacher(
        db,
        assignment=assignment,
        new_teacher_id=payload.newTeacherId,
        transfer_date=transfer_date,
        admin_user_id=user.id,
    )
    db.flush()
    log_audit_event(
        db,
        "teacher_assignment.transferred",
        user_id=user.id,
        request=request,
        details={
            "endedAssignmentId": old_assignment.id,
            "newAssignmentId": new_assignment.id,
            "schoolId": assignment.school_id,
            "classLevelId": assignment.class_level_id,
            "section": assignment.section,
            "boardCourseId": assignment.board_course_id,
            "fromTeacherId": old_teacher_id,
            "toTeacherId": payload.newTeacherId,
            "transferDate": payload.transferDate,
        },
    )
    db.commit()
    db.refresh(old_assignment)
    db.refresh(new_assignment)
    return {"endedAssignment": _assignment_dict(old_assignment), "newAssignment": _assignment_dict(new_assignment)}


@router.post("/{assignment_id}/end")
def end_teacher_assignment(
    assignment_id: str,
    payload: EndAssignmentRequest,
    request: Request,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """Ends a class with no successor (#276): the section has no teacher
    for this subject until one is assigned."""
    assignment = _own_assignment(db, user, assignment_id)
    end_date = _parse_date(payload.endDate, "End date")
    teacher_assignment_service.end_assignment(db, assignment=assignment, end_date=end_date)
    log_audit_event(
        db,
        "teacher_assignment.ended",
        user_id=user.id,
        request=request,
        details={
            "assignmentId": assignment.id,
            "schoolId": assignment.school_id,
            "teacherId": assignment.teacher_id,
            "classLevelId": assignment.class_level_id,
            "section": assignment.section,
            "boardCourseId": assignment.board_course_id,
            "endDate": payload.endDate,
        },
    )
    db.commit()
    db.refresh(assignment)
    return _assignment_dict(assignment)


@router.post("/transfer-many")
def transfer_many(
    payload: TransferManyRequest,
    request: Request,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """Moves several classes to one teacher on one date, all or nothing
    (#276). The school is the first class's own, as for a single transfer;
    every other class must be in that school too."""
    if not payload.assignmentIds:
        api_error(422, "VALIDATION_ERROR", "Choose at least one class to move.")
    first = _own_assignment(db, user, payload.assignmentIds[0])
    transfer_date = _parse_date(payload.transferDate, "Transfer date")
    moved = teacher_assignment_service.transfer_many(
        db,
        school_id=first.school_id,
        assignment_ids=payload.assignmentIds,
        new_teacher_id=payload.newTeacherId,
        transfer_date=transfer_date,
        admin_user_id=user.id,
    )
    for old_row, new_row in moved:
        log_audit_event(
            db,
            "teacher_assignment.transferred",
            user_id=user.id,
            request=request,
            details={
                "endedAssignmentId": old_row.id,
                "newAssignmentId": new_row.id,
                "schoolId": old_row.school_id,
                "classLevelId": old_row.class_level_id,
                "section": old_row.section,
                "boardCourseId": old_row.board_course_id,
                "fromTeacherId": old_row.teacher_id,
                "toTeacherId": new_row.teacher_id,
                "transferDate": payload.transferDate,
            },
        )
    db.commit()
    return {
        "moved": [
            {"endedAssignment": _assignment_dict(old_row), "newAssignment": _assignment_dict(new_row)}
            for old_row, new_row in moved
        ]
    }


@router.get("/waiting")
def waiting_for_marks(
    ids: list[str] = Query(default=[]),
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """What is still waiting for marks in each of these classes, for the
    change dialog to say before an admin moves or ends one (#276).
    `withoutTeacher` is last school year's work still waiting in this class
    (NEW-P4-4): after the change no new teacher can mark it, so it is on
    Unassigned Marking, and the dialog says so rather than "Nothing is
    waiting". Commits the hand-in of timed-out mock sittings the counts make."""
    out = []
    gaps: dict[str, dict[str, int]] = {}
    for assignment_id in dict.fromkeys(ids):
        assignment = _own_assignment(db, user, assignment_id)
        practice, papers = teacher_assignment_service.waiting_counts(db, assignment)
        if assignment.school_id not in gaps:
            gaps[assignment.school_id] = marking_gap_service.earlier_waiting_by_section(db, assignment.school_id)
        key = f"{assignment.class_level_id}|{assignment.section}|{assignment.board_course_id}"
        out.append({
            "assignmentId": assignment.id,
            "label": teacher_assignment_service.section_label(assignment),
            "teacherName": assignment.teacher.user.full_name if assignment.teacher and assignment.teacher.user else None,
            "waitingPractice": practice,
            "waitingPapers": papers,
            "withoutTeacher": gaps[assignment.school_id].get(key, 0),
        })
    db.commit()
    return {"classes": out}


@router.get("")
def list_teacher_assignments(
    schoolId: str | None = None,
    teacherId: str | None = None,
    classLevelId: str | None = None,
    section: str | None = None,
    boardCourseId: str | None = None,
    includeEnded: bool = False,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    school_id = _resolve_school_id(db, user, schoolId)
    query = db.query(TeacherSectionAssignment).filter(TeacherSectionAssignment.school_id == school_id)
    if teacherId:
        query = query.filter(TeacherSectionAssignment.teacher_id == teacherId)
    if classLevelId:
        query = query.filter(TeacherSectionAssignment.class_level_id == classLevelId)
    if section:
        query = query.filter(TeacherSectionAssignment.section == section.strip())
    if boardCourseId:
        query = query.filter(TeacherSectionAssignment.board_course_id == boardCourseId)
    if not includeEnded:
        query = query.filter(TeacherSectionAssignment.end_date.is_(None))
    rows = query.order_by(TeacherSectionAssignment.start_date.desc()).all()
    return {"assignments": [_assignment_dict(row) for row in rows]}


@router.get("/my-sections")
def list_my_sections(
    teacher: Teacher = Depends(get_current_teacher),
    db: Session = Depends(get_db),
):
    """A teacher's own currently-active sections -- the foundation the
    Practice Tracker/Assign Practice redesign (Phase 1) scopes its class
    picker and default views against, instead of the whole school."""
    rows = teacher_assignment_service.get_current_sections_for_teacher(db, teacher.id)
    return {"sections": [_assignment_dict(row) for row in rows]}
