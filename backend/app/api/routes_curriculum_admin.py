"""Admin curriculum-studio endpoints: draft -> review -> publish workflow for
master content (Chapter/ConceptLesson/Question), plus mapping a published
chapter into a school's own calendar (SchoolCurriculumMap).

New for Phase 2 (18 Aug 2026) -- this is the API layer behind the exit
gate's "Admin UI to draft, review, publish, and map a chapter"
(IMPLEMENTATION_ROADMAP.md, Phase 2). Task #25's admin UI is the client of
everything in this file.

Authorization split, straight from the blueprint (Section 6.4: "Within
ADMIN, use capability scopes such as PLATFORM_ADMIN and SCHOOL_ADMIN so a
school coordinator cannot publish global curriculum or view another
school"):
  - Chapter/ConceptLesson/Question status transitions touch master content
    shared by every school -- SUPER_ADMIN only. A school's own ADMIN never
    gets to change what "published" means platform-wide. Reading chapters
    (list/detail) is open to both roles, but a school's ADMIN only ever sees
    PUBLISHED chapters -- draft/in-review content isn't reviewed yet, and
    all a school coordinator needs this list for is picking something to
    map (see list_chapters()/get_chapter() below).
  - SchoolCurriculumMap is the one school-scoped table here (see
    app/models/curriculum.py's own docstring). A school's ADMIN manages
    only their own school_id, resolved server-side from their SchoolAdmin
    row -- never trusted from client input. SUPER_ADMIN may act on any
    school by supplying schoolId explicitly (e.g. onboarding support).

Status transitions are explicit allow-lists (_CHAPTER_TRANSITIONS etc.)
rather than free-form status writes, so an admin can't skip straight from
DRAFT to PUBLISHED by PATCHing the field directly. Publishing a chapter
additionally re-checks blueprint Section 15.1's "publishing requires
validation and approval": import always lands in DRAFT (see
curriculum_import_service.py), so a chapter can only reach PUBLISHED from
REVIEW, must have at least one concept lesson, and every concept lesson
must have at least one question that has itself cleared APPROVED/PUBLISHED
review -- otherwise a chapter with no real question coverage could go live
for students.
"""
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.school_scope import SCHOOL_NOT_FOUND, admin_school, board_label, school_board_ids, school_board_ids_strict
from app.core.errors import api_error, status_words
from app.database import get_db
from app.dependencies import require_roles
from app.models import (
    Board,
    BoardCourse,
    Chapter,
    ClassLevel,
    ConceptLesson,
    CourseDisciplineMap,
    CurriculumVersion,
    Discipline,
    LearningActivity,
    LearningActivityQuestion,
    Question,
    School,
    SchoolAdmin,
    SchoolCurriculumMap,
    Teacher,
    User,
)
from app.services import figures, question_approval_service, repeat_service, units, upload_rule_service
from app.services.audit_service import log_audit_event
from app.services.learning_service import (
    READY_QUESTION_STATUSES,
    clean_marking_fields,
    generate_activities_for_chapter,
    marking_notes,
    marking_rule,
)
from app.services.question_quality_service import run_quality_checks

router = APIRouter(prefix="/api/curriculum-admin", tags=["curriculum-admin"])

# --- status state machines ------------------------------------------------
# Deliberately explicit rather than "any status is a valid target" -- see
# module docstring. REVIEW -> DRAFT ("send back") and APPROVED -> SME_REVIEW
# / PUBLISHED -> SME_REVIEW ("pull back for rework") are the two allowed
# backward moves; nothing skips a step forward.

_CHAPTER_TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"REVIEW"},
    "REVIEW": {"PUBLISHED", "DRAFT"},
    "PUBLISHED": {"ARCHIVED"},
    "ARCHIVED": {"DRAFT"},
}

_CONCEPT_LESSON_TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"REVIEW"},
    "REVIEW": {"PUBLISHED", "DRAFT"},
    "PUBLISHED": {"ARCHIVED"},
    "ARCHIVED": {"DRAFT"},
}

_QUESTION_TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"SME_REVIEW"},
    "SME_REVIEW": {"APPROVED", "DRAFT"},
    "APPROVED": {"PUBLISHED", "SME_REVIEW"},
    "PUBLISHED": {"SME_REVIEW"},
}

_CURRICULUM_VERSION_TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"REVIEW"},
    "REVIEW": {"PUBLISHED", "DRAFT"},
    "PUBLISHED": {"ARCHIVED"},
    "ARCHIVED": {"DRAFT"},
}


class StatusChangeRequest(BaseModel):
    status: str


class CurriculumVersionRequest(BaseModel):
    boardId: str
    code: str
    label: str
    status: str = "DRAFT"
    effectiveFrom: str | None = None
    effectiveTo: str | None = None


class SchoolCurriculumMapRequest(BaseModel):
    schoolId: str | None = None  # SUPER_ADMIN only -- ADMIN's own school is always used instead
    boardCourseId: str
    chapterId: str
    className: str | None = None
    teacherId: str | None = None
    plannedStartDate: str | None = None
    plannedEndDate: str | None = None
    textbookReference: str | None = None
    sequence: int = 1


class SchoolCurriculumMapRescheduleRequest(BaseModel):
    """Everything here is optional -- a reschedule is a partial patch, not a
    full replace. Only the fields an admin actually wants to change need to
    be sent. This is the "shift the dates without deleting and recreating
    the mapping" path (19 Aug 2026, see migration d8a3f6c1b2e7's docstring)
    that turns a holiday/election/festival/health-closure date slip into a
    two-click edit instead of a rebuild."""
    teacherId: str | None = None
    plannedStartDate: str | None = None
    plannedEndDate: str | None = None
    textbookReference: str | None = None
    sequence: int | None = None


MAPPING_NOT_FOUND = "That chapter is no longer in this school's calendar. It may have been removed."


def _resolve_school_id(
    db: Session, user: User, requested_school_id: str | None, *, not_found_message: str = SCHOOL_NOT_FOUND
) -> str:
    """ADMIN always acts on their own school, looked up server-side from
    their SchoolAdmin row, so a crafted request can't map curriculum into a
    school the caller doesn't belong to. SUPER_ADMIN has no school of their
    own and must name one that exists. Since A-022 (2 Dec 2026) this is
    school_scope.admin_school, shared with every admin route: another
    school's id, or a record in another school, is the same 404 a made-up
    id gets."""
    return admin_school(db, user, requested_school_id, not_found_message=not_found_message).id


def _resolve_school_id_for_read(db: Session, user: User, requested_school_id: str | None) -> str:
    """Read-only variant of _resolve_school_id that also accepts TEACHER,
    resolved from Teacher.school_id -- added for Phase 3's teacher "Assign"
    workspace, which needs to browse (never mutate) its own school's mapped
    curriculum to pick a chapter to assign practice from. Every ADMIN-only
    write path in this file keeps using _resolve_school_id above,
    unchanged."""
    if user.role == "TEACHER":
        teacher = db.query(Teacher).filter(Teacher.user_id == user.id).first()
        if not teacher or not teacher.is_active:
            api_error(403, "FORBIDDEN", "Your teacher profile isn't active. Please ask your school admin.")
        if requested_school_id and requested_school_id != teacher.school_id:
            api_error(404, "NOT_FOUND", SCHOOL_NOT_FOUND)
        return teacher.school_id
    return _resolve_school_id(db, user, requested_school_id)


# A school sees only its own board's content (#244, 19 Nov 2026). The
# board-family table and the matching live in school_scope.py, shared with
# the practice-set list in routes_learning.py.


def _own_board_ids(db: Session, user: User) -> set[str] | None:
    """The board ids a school ADMIN may see, or None for no limit: a
    SUPER_ADMIN, a school with no board set, or a board this table does not
    know (never lock a school out of everything over a spelling)."""
    if user.role != "ADMIN":
        return None
    school_admin = db.query(SchoolAdmin).filter(SchoolAdmin.user_id == user.id).first()
    school = db.get(School, school_admin.school_id) if school_admin else None
    return school_board_ids(db, school)


def _validate_teacher_in_school(db: Session, teacher_id: str | None, school_id: str) -> None:
    """A12 fix (30 Sep 2026 security/DPDP review): teacherId was stored on a
    SchoolCurriculumMap with no check it belongs to the mapping's own
    school, so a mapping could reference another school's teacher. Mirrors
    the check teacher_assignment_service.py already applies (`if not
    teacher or teacher.school_id != school_id`)."""
    if not teacher_id:
        return
    teacher = db.get(Teacher, teacher_id)
    if not teacher or teacher.school_id != school_id:
        api_error(422, "VALIDATION_ERROR", "That teacher belongs to a different school. Please choose a teacher from this school.")


def _apply_transition(current_status: str, requested_status: str, transitions: dict[str, set[str]], label: str) -> None:
    allowed = transitions.get(current_status, set())
    if requested_status not in allowed:
        api_error(
            409,
            "INVALID_STATUS_TRANSITION",
            f"{label} can't move from {status_words(current_status)} to {status_words(requested_status)}.",
            {"from": current_status, "to": requested_status, "allowed": sorted(allowed)},
        )


def _chapter_counts_many(
    db: Session, chapter_ids: list[str], *, ready_only: bool = False
) -> dict[str, tuple[int, int]]:
    """chapter id -> (lessons, bank questions), in two grouped queries
    however many chapters (Phase 5 Batch 2, 14 Dec 2026: the list used to ask
    twice per chapter, 129 queries for 60 chapters). `ready_only` (a school's
    admin, A-051, P4-D10): approved or published questions only, what its
    students can be given, and nothing of Krama's review backlog."""
    from sqlalchemy import func

    if not chapter_ids:
        return {}
    lessons = dict(
        db.query(ConceptLesson.chapter_id, func.count(ConceptLesson.id))
        .filter(ConceptLesson.chapter_id.in_(chapter_ids))
        .group_by(ConceptLesson.chapter_id)
        .all()
    )
    questions = (
        db.query(ConceptLesson.chapter_id, func.count(Question.id))
        .join(Question, Question.concept_lesson_id == ConceptLesson.id)
        .filter(ConceptLesson.chapter_id.in_(chapter_ids), Question.origin == "BANK")
    )
    if ready_only:
        questions = questions.filter(Question.status.in_(READY_QUESTION_STATUSES))
    by_chapter = dict(questions.group_by(ConceptLesson.chapter_id).all())
    return {cid: (int(lessons.get(cid, 0)), int(by_chapter.get(cid, 0))) for cid in chapter_ids}


def _chapter_counts(db: Session, chapter_id: str, *, ready_only: bool = False) -> tuple[int, int]:
    """(lessons, bank questions) of one chapter; see _chapter_counts_many."""
    return _chapter_counts_many(db, [chapter_id], ready_only=ready_only)[chapter_id]


def _lesson_question_counts(db: Session, lesson_ids: list[str], *, ready_only: bool = False) -> dict[str, int]:
    """lesson id -> bank questions, in one grouped query (Phase 5 Batch 2)."""
    from sqlalchemy import func

    if not lesson_ids:
        return {}
    counted = db.query(Question.concept_lesson_id, func.count(Question.id)).filter(
        Question.concept_lesson_id.in_(lesson_ids), Question.origin == "BANK"
    )
    if ready_only:
        counted = counted.filter(Question.status.in_(READY_QUESTION_STATUSES))
    return {lid: int(n) for lid, n in counted.group_by(Question.concept_lesson_id).all()}


def _review_progress(db: Session, chapter_ids: list[str]) -> dict[str, dict[str, dict[str, int]]]:
    """chapter id -> lesson id -> how far its bank questions are through
    review, for Curriculum Studio's progress bars (#212, 29 Oct 2026): one
    grouped query, not one per lesson. "flagged" counts what the quality
    checks have flagged so far (they run when a lesson's questions are read
    or bulk-approved)."""
    from sqlalchemy import case, func

    out: dict[str, dict[str, dict[str, int]]] = {}
    if not chapter_ids:
        return out
    approved = func.sum(case((Question.status.in_(("APPROVED", "PUBLISHED")), 1), else_=0))
    review = func.sum(case((Question.status == "SME_REVIEW", 1), else_=0))
    # Flagged and still undecided: one approved by hand after reading it is decided (review, 29 Oct).
    flagged = func.sum(
        case((Question.quality_status == "FLAGGED", case((Question.status.in_(("APPROVED", "PUBLISHED")), 0), else_=1)), else_=0)
    )
    rows = (
        db.query(ConceptLesson.chapter_id, ConceptLesson.id, approved, review, flagged)
        .join(Question, Question.concept_lesson_id == ConceptLesson.id)
        .filter(ConceptLesson.chapter_id.in_(chapter_ids), Question.origin == "BANK")
        .group_by(ConceptLesson.chapter_id, ConceptLesson.id)
    )
    for chapter_id, lesson_id, a, r, f in rows:
        out.setdefault(chapter_id, {})[lesson_id] = {"approved": int(a or 0), "inReview": int(r or 0), "flagged": int(f or 0)}
    return out


def _chapter_summary(chapter: Chapter, lesson_count: int, question_count: int) -> dict:
    # Which board and class the chapter belongs to, so a list of chapters from
    # several classes can say which is which (#244: CH01 appeared three times).
    course = chapter.board_course
    return {
        "boardCode": course.board.code if course and course.board else None,
        # What people read for the board (P4-D9): "ICSE", never "CISCE".
        "boardName": board_label(course.board.code, course.board.display_name) if course and course.board else None,
        "classLevelCode": course.class_level.code if course and course.class_level else None,
        "id": chapter.id,
        "code": chapter.code,
        "chapterNo": chapter.chapter_no,
        "title": chapter.title,
        "status": chapter.status,
        "disciplineId": chapter.discipline_id,
        "boardCourseId": chapter.board_course_id,
        "curriculumVersionId": chapter.curriculum_version_id,
        "termId": chapter.term_id,
        "sequence": chapter.sequence,
        "conceptLessonCount": lesson_count,
        "questionCount": question_count,
        "createdAt": chapter.created_at.isoformat() if chapter.created_at else None,
        "updatedAt": chapter.updated_at.isoformat() if chapter.updated_at else None,
    }


def _map_summary(mapping: SchoolCurriculumMap, chapter: Chapter | None = None) -> dict:
    return {
        "id": mapping.id,
        "schoolId": mapping.school_id,
        "boardCourseId": mapping.board_course_id,
        "chapterId": mapping.chapter_id,
        # Added for Phase 3's teacher Assign workspace (chapter is optional
        # and only passed by list_school_curriculum_maps below -- the other
        # two call sites, create/reschedule, are unchanged and simply omit
        # it, same as before this field existed).
        "chapterTitle": chapter.title if chapter else None,
        "chapterCode": chapter.code if chapter else None,
        "chapterStatus": chapter.status if chapter else None,
        # The chapter's own course, which can differ from the entry's (it
        # is not checked when the entry is made). Practice from the
        # chapter goes only to a section of this course: the server checks
        # the teacher holds it (routes_learning.py), so Assign Practice
        # offers the chapter only for those sections (#263).
        "chapterBoardCourseId": chapter.board_course_id if chapter else None,
        "className": mapping.class_name,
        "teacherId": mapping.teacher_id,
        "plannedStartDate": mapping.planned_start_date,
        "plannedEndDate": mapping.planned_end_date,
        "textbookReference": mapping.textbook_reference,
        "sequence": mapping.sequence,
    }


# --- Chapter -----------------------------------------------------------


@router.get("/chapters")
def list_chapters(
    status: str | None = None,
    discipline_id: str | None = None,
    board_id: str | None = None,
    class_level_id: str | None = None,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """SUPER_ADMIN sees every chapter at any status -- content governance
    happens here. A school's own ADMIN only ever sees chapters that are
    BOTH individually PUBLISHED AND belong to a PUBLISHED curriculum
    version/edition (any status filter they pass is overridden) -- a
    chapter can be status=PUBLISHED while its whole syllabus edition is
    still in DRAFT/REVIEW (e.g. next year's edition being prepared ahead of
    time), and a school coordinator must not see or map into that edition
    before the platform owner actually rolls it out. draft/in-review
    content isn't reviewed/approved yet and a school coordinator's only
    real use for this list is picking a chapter to map into their
    calendar -- see SchoolCurriculumMap below, which enforces the same
    rule server-side.

    board_id/class_level_id add cascading Board -> Class filters on top of
    the existing discipline_id (Subject) filter (19 Aug 2026, Shailesh: the
    review list and the mapping form should filter by board/class/subject
    instead of showing one flat list) -- both join through BoardCourse,
    since that's where a Chapter's board+class actually live."""
    query = db.query(Chapter)
    if user.role == "ADMIN":
        query = (
            query.join(CurriculumVersion, Chapter.curriculum_version_id == CurriculumVersion.id)
            .filter(Chapter.status == "PUBLISHED", CurriculumVersion.status == "PUBLISHED")
        )
    elif status:
        query = query.filter(Chapter.status == status.strip().upper())
    if discipline_id:
        query = query.filter(Chapter.discipline_id == discipline_id)
    own_boards = _own_board_ids(db, user)
    if board_id or class_level_id or own_boards:
        query = query.join(BoardCourse, Chapter.board_course_id == BoardCourse.id)
        if own_boards:
            query = query.filter(BoardCourse.board_id.in_(own_boards))
        if board_id:
            query = query.filter(BoardCourse.board_id == board_id)
        if class_level_id:
            query = query.filter(BoardCourse.class_level_id == class_level_id)
    chapters = query.order_by(Chapter.chapter_no).all()

    payload = []
    # Review progress for the Super Admin's list (#212); a school's admin
    # sees published chapters only and has no use for it.
    progress = _review_progress(db, [c.id for c in chapters]) if user.role == "SUPER_ADMIN" else {}
    published_lessons: dict[str, int] = {}
    draft_activities: dict[str, int] = {}
    if user.role == "SUPER_ADMIN" and chapters:
        from sqlalchemy import func

        for chapter_id, n in (
            db.query(ConceptLesson.chapter_id, func.count(ConceptLesson.id))
            .filter(ConceptLesson.chapter_id.in_([c.id for c in chapters]), ConceptLesson.status == "PUBLISHED")
            .group_by(ConceptLesson.chapter_id)
        ):
            published_lessons[chapter_id] = n
        for chapter_id, n in (
            db.query(LearningActivity.chapter_id, func.count(LearningActivity.id))
            .filter(LearningActivity.chapter_id.in_([c.id for c in chapters]), LearningActivity.status == "DRAFT")
            .group_by(LearningActivity.chapter_id)
        ):
            draft_activities[chapter_id] = n
    counts = _chapter_counts_many(db, [c.id for c in chapters], ready_only=user.role != "SUPER_ADMIN")
    for chapter in chapters:
        lesson_count, question_count = counts[chapter.id]
        summary = _chapter_summary(chapter, lesson_count, question_count)
        if user.role == "SUPER_ADMIN":
            lessons = progress.get(chapter.id, {}).values()
            summary["approvedQuestionCount"] = sum(x["approved"] for x in lessons)
            summary["flaggedQuestionCount"] = sum(x["flagged"] for x in lessons)
            summary["publishedLessonCount"] = published_lessons.get(chapter.id, 0)
            summary["draftActivityCount"] = draft_activities.get(chapter.id, 0)
        payload.append(summary)
    return {"chapters": payload}


CHAPTER_NOT_FOUND = "That chapter couldn't be found. It may have been removed."


def _chapter_a_school_admin_may_see(db: Session, user: User, chapter_id: str) -> Chapter | None:
    """The chapter, or None when the caller is to be told it doesn't exist.

    A school's ADMIN sees a chapter only when it and its whole syllabus
    edition are published and it is on the school's own board (A-034), the
    same rule list_chapters applies. Anything else reads like a made-up id,
    so probing ids confirms nothing (A-034; NEW-G6-1 for the calendar). A
    SUPER_ADMIN gets every chapter that exists; the routes keep their own
    precise wording for them."""
    chapter = db.get(Chapter, chapter_id) if chapter_id else None
    if not chapter or user.role == "SUPER_ADMIN":
        return chapter
    if chapter.status != "PUBLISHED" or chapter.curriculum_version.status != "PUBLISHED":
        return None
    own_boards = _own_board_ids(db, user)
    if own_boards and (chapter.board_course is None or chapter.board_course.board_id not in own_boards):
        return None
    return chapter


@router.get("/chapters/{chapter_id}")
def get_chapter(
    chapter_id: str,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    chapter = _chapter_a_school_admin_may_see(db, user, chapter_id)
    if not chapter:
        api_error(404, "NOT_FOUND", CHAPTER_NOT_FOUND)

    # A school's admin: approved or published questions only (A-051).
    ready_only = user.role != "SUPER_ADMIN"
    lessons = (
        db.query(ConceptLesson)
        .filter(ConceptLesson.chapter_id == chapter.id)
        .order_by(ConceptLesson.sequence)
        .all()
    )
    lesson_payload = []
    total_questions = 0
    progress = _review_progress(db, [chapter.id]).get(chapter.id, {}) if user.role == "SUPER_ADMIN" else {}
    per_lesson = _lesson_question_counts(db, [lesson.id for lesson in lessons], ready_only=ready_only)
    for lesson in lessons:
        question_count = per_lesson.get(lesson.id, 0)
        total_questions += question_count
        lesson_payload.append(
            {
                "id": lesson.id,
                "code": lesson.code,
                "title": lesson.title,
                "sequence": lesson.sequence,
                "questionCount": question_count,
                # A school's admin gets every skill, as the Question Bank
                # lists them (practice draws approved questions from any
                # skill of the chapter), but never a skill's Draft or
                # Published state: that is Krama's review (P4-D10, R4-5).
                **(
                    {
                        "status": lesson.status,
                        "review": progress.get(lesson.id, {"approved": 0, "inReview": 0, "flagged": 0}),
                    }
                    if user.role == "SUPER_ADMIN"
                    else {}
                ),
            }
        )

    result = _chapter_summary(chapter, len(lessons), total_questions)
    result["conceptLessons"] = lesson_payload
    if user.role == "SUPER_ADMIN":
        result["draftActivityCount"] = (
            db.query(LearningActivity)
            .filter(LearningActivity.chapter_id == chapter.id, LearningActivity.status == "DRAFT")
            .count()
        )
    return result


def _chapter_publish_blocker(db: Session, chapter: Chapter) -> dict | None:
    """Why this chapter can't be published yet, or None when it can."""
    lessons = db.query(ConceptLesson).filter(ConceptLesson.chapter_id == chapter.id).all()
    if not lessons:
        return {"message": "This chapter has no concept lessons yet, so it can't be published."}
    # One grouped query for every lesson (NEW-P5-7), not one per lesson.
    ready = _lesson_question_counts(db, [lesson.id for lesson in lessons], ready_only=True)
    missing = [lesson.code for lesson in lessons if not ready.get(lesson.id)]
    if missing:
        return {
            "message": "Every concept lesson needs at least one approved question before the chapter can be published.",
            "details": {"conceptLessonsMissingQuestions": missing},
        }
    return None


@router.patch("/chapters/{chapter_id}/status")
def update_chapter_status(
    chapter_id: str,
    payload: StatusChangeRequest,
    request: Request,
    user: User = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    chapter = db.get(Chapter, chapter_id)
    if not chapter:
        api_error(404, "NOT_FOUND", "That chapter couldn't be found. It may have been removed.")

    requested_status = payload.status.strip().upper()
    _apply_transition(chapter.status, requested_status, _CHAPTER_TRANSITIONS, "Chapter")

    if requested_status == "PUBLISHED":
        not_ready = _chapter_publish_blocker(db, chapter)
        if not_ready:
            api_error(409, "CHAPTER_NOT_READY", not_ready["message"], not_ready.get("details"))

    previous_status = chapter.status
    chapter.status = requested_status
    log_audit_event(
        db,
        "curriculum.chapter.status_changed",
        user_id=user.id,
        request=request,
        details={"chapterId": chapter.id, "chapterCode": chapter.code, "from": previous_status, "to": requested_status},
    )
    released: dict[str, int] = {}
    if requested_status == "PUBLISHED":
        # Publishing a chapter publishes what is in it, as Approve and
        # Publish does (Phase 6 rehearsal, finding B: CH04 went live with its
        # skill still in review). Unlike Approve and Publish, this approves
        # no question: a set holding one that isn't approved stays Draft.
        # The status and its audit row are written first, because the
        # practice-set generator commits part-way through.
        n_lessons, n_activities = _release_chapter_content(db, chapter, user)
        released = {"lessonsPublished": n_lessons, "activitiesPublished": n_activities}
        log_audit_event(
            db,
            "curriculum.chapter.content_released",
            user_id=user.id,
            request=request,
            details={"chapterId": chapter.id, "chapterCode": chapter.code, "via": "publish-chapter", **released},
        )
    db.commit()
    db.refresh(chapter)
    lesson_count, question_count = _chapter_counts(db, chapter.id)
    return {**_chapter_summary(chapter, lesson_count, question_count), **released}


def _release_chapter_content(db: Session, chapter: Chapter, user: User) -> tuple[int, int]:
    """What "published" has to mean for a chapter to be usable: its concept
    lessons published (the student skill map reads only published lessons),
    its practice activities generated, and every activity whose questions are
    all approved published (teachers assign from published activities).
    Returns (lessons published, activities published). Idempotent."""
    lessons_published = 0
    # NEW-P5-9 (Phase 5 close-out, 16 Dec 2026): which of the chapter's
    # lessons have a ready bank question, in one grouped query instead of
    # one per lesson. Same rule as before.
    ready_lessons = {
        lesson_id
        for (lesson_id,) in db.query(Question.concept_lesson_id)
        .join(ConceptLesson, Question.concept_lesson_id == ConceptLesson.id)
        .filter(
            ConceptLesson.chapter_id == chapter.id,
            Question.status.in_(READY_QUESTION_STATUSES),
            Question.origin == "BANK",
        )
        .distinct()
    }
    for lesson in db.query(ConceptLesson).filter(ConceptLesson.chapter_id == chapter.id).all():
        if lesson.status in ("PUBLISHED", "ARCHIVED"):
            continue
        if lesson.id not in ready_lessons:
            continue
        if lesson.status == "DRAFT":
            lesson.status = "REVIEW"
        lesson.status = "PUBLISHED"
        lessons_published += 1
    db.flush()
    generate_activities_for_chapter(db, chapter, user.id)

    not_ready = (
        db.query(LearningActivityQuestion.learning_activity_id)
        .join(Question, LearningActivityQuestion.question_id == Question.id)
        .filter(Question.status.notin_(READY_QUESTION_STATUSES))
        .distinct()
    )
    has_questions = db.query(LearningActivityQuestion.learning_activity_id).distinct()
    activities = (
        db.query(LearningActivity)
        .filter(
            LearningActivity.chapter_id == chapter.id,
            LearningActivity.status == "DRAFT",
            LearningActivity.id.in_(has_questions),
            LearningActivity.id.notin_(not_ready),
        )
        .all()
    )
    for activity in activities:
        activity.status = "PUBLISHED"
    return lessons_published, len(activities)


class ApproveAndPublishRequest(BaseModel):
    chapterIds: list[str]
    includeUnverified: bool = True


@router.post("/chapters/approve-and-publish")
def approve_and_publish_chapters(
    payload: ApproveAndPublishRequest,
    request: Request,
    user: User = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """The whole path in one click (Shailesh, 11 Nov 2026): approve every
    question the gate allows, send Draft chapters to review, and publish each
    chapter that clears the normal readiness gate. FLAGGED questions are still
    left for a human, so a chapter whose lessons depend on them stays in
    Review and is reported back rather than published. Archived chapters are
    never touched."""
    chapters = (
        db.query(Chapter).filter(Chapter.id.in_(payload.chapterIds), Chapter.status != "ARCHIVED").order_by(Chapter.code).all()
        if payload.chapterIds
        else []
    )
    questions = (
        db.query(Question)
        .join(ConceptLesson, Question.concept_lesson_id == ConceptLesson.id)
        .filter(ConceptLesson.chapter_id.in_([c.id for c in chapters]), Question.origin == "BANK")
        .order_by(Question.code)
        .all()
        if chapters
        else []
    )
    approval = _bulk_approve_questions(
        db, questions, payload.includeUnverified,
        user=user, request=request,
        scope={"chapterIds": [c.id for c in chapters], "via": "approve-and-publish"},
    )
    published: list[str] = []
    already: list[str] = []
    held: list[dict] = []
    lessons_published = 0
    activities_published = 0
    for chapter in chapters:
        if chapter.status == "PUBLISHED":
            already.append(chapter.code)
            n_lessons, n_activities = _release_chapter_content(db, chapter, user)
            lessons_published += n_lessons
            activities_published += n_activities
            continue
        blocker = _chapter_publish_blocker(db, chapter)
        if blocker:
            if chapter.status == "DRAFT":
                chapter.status = "REVIEW"
            held.append({"code": chapter.code, "title": chapter.title, "reason": blocker["message"]})
            continue
        if chapter.status == "DRAFT":
            chapter.status = "REVIEW"
        chapter.status = "PUBLISHED"
        published.append(chapter.code)
        n_lessons, n_activities = _release_chapter_content(db, chapter, user)
        lessons_published += n_lessons
        activities_published += n_activities
    log_audit_event(
        db,
        "curriculum.chapter.bulk_published",
        user_id=user.id,
        request=request,
        details={
            "published": published,
            "alreadyPublished": already,
            "held": [h["code"] for h in held],
            "lessonsPublished": lessons_published,
            "activitiesPublished": activities_published,
        },
    )
    db.commit()
    return {
        **approval,
        "publishedChapters": published,
        "alreadyPublishedChapters": already,
        "heldChapters": held,
        "lessonsPublished": lessons_published,
        "activitiesPublished": activities_published,
    }


class BulkChapterStatusRequest(BaseModel):
    chapterIds: list[str] | None = None  # None = every chapter currently eligible for the transition
    status: str = "REVIEW"


@router.post("/chapters/bulk-status")
def bulk_update_chapter_status(
    payload: BulkChapterStatusRequest,
    request: Request,
    user: User = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """Bulk "Send All to Review" (Shailesh, 18 Aug 2026: moving 15 chapters
    into review one click at a time is needless friction). Deliberately
    only wired up for DRAFT -> REVIEW in practice -- REVIEW isn't visible to
    any school (only PUBLISHED is), so batching this move exposes nothing
    unreviewed to a student; it only changes which queue a chapter sits in.
    Publishing itself stays one-at-a-time via the existing single-chapter
    endpoint, since that's the step with a real readiness gate. Skips (does
    not error on) any chapter that isn't a valid DRAFT->REVIEW candidate, so
    one already-published chapter in the list doesn't block the rest."""
    requested_status = payload.status.strip().upper()
    if requested_status != "REVIEW":
        # Only Send to Review is a bulk move (Phase 6 rehearsal, F2): with no
        # chapterIds this acts on every chapter, and Publish, Archive or Back to
        # Draft for all of them at once is never what anyone means. Publishing
        # also has its readiness check, which this route does not run.
        api_error(
            400,
            "BULK_STATUS_NOT_ALLOWED",
            "Only Send to Review can be done for many chapters at once. Publish, archive or send back each chapter on its own page.",
        )
    query = db.query(Chapter)
    if payload.chapterIds:
        query = query.filter(Chapter.id.in_(payload.chapterIds))
    chapters = query.all()

    updated: list[str] = []
    skipped: list[str] = []
    for chapter in chapters:
        allowed = _CHAPTER_TRANSITIONS.get(chapter.status, set())
        if requested_status in allowed:
            chapter.status = requested_status
            updated.append(chapter.code)
        else:
            skipped.append(chapter.code)
    log_audit_event(
        db,
        "curriculum.chapter.bulk_status_changed",
        user_id=user.id,
        request=request,
        details={"to": requested_status, "updatedChapters": updated, "skippedChapters": skipped},
    )
    db.commit()
    return {"updatedChapters": updated, "skippedChapters": skipped}


# --- ConceptLesson -------------------------------------------------------


@router.patch("/concept-lessons/{concept_lesson_id}/status")
def update_concept_lesson_status(
    concept_lesson_id: str,
    payload: StatusChangeRequest,
    request: Request,
    user: User = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    lesson = db.get(ConceptLesson, concept_lesson_id)
    if not lesson:
        api_error(404, "NOT_FOUND", "That concept lesson couldn't be found. It may have been removed.")

    requested_status = payload.status.strip().upper()
    _apply_transition(lesson.status, requested_status, _CONCEPT_LESSON_TRANSITIONS, "Concept lesson")
    if requested_status == "PUBLISHED" and not _lesson_question_counts(db, [lesson.id], ready_only=True):
        # The same rule the chapter's publish and Approve and Publish apply to
        # each skill (Phase 6 rehearsal, finding A): one approved question is
        # enough; none is not.
        api_error(
            409,
            "LESSON_NOT_READY",
            "This skill has no approved questions yet, so it can't be published. Approve at least one of its questions first.",
        )

    previous_status = lesson.status
    lesson.status = requested_status
    log_audit_event(
        db,
        "curriculum.concept_lesson.status_changed",
        user_id=user.id,
        request=request,
        details={"conceptLessonId": lesson.id, "code": lesson.code, "from": previous_status, "to": requested_status},
    )
    db.commit()
    db.refresh(lesson)
    return {"id": lesson.id, "code": lesson.code, "status": lesson.status}


# --- Question ------------------------------------------------------------


def _question_detail(question: Question) -> dict:
    return {
        "id": question.id,
        "code": question.code,
        "conceptLessonId": question.concept_lesson_id,
        "questionType": question.question_type,
        "difficulty": question.difficulty,
        "competency": question.competency,
        "stem": question.stem,
        "optionA": question.option_a,
        "optionB": question.option_b,
        "optionC": question.option_c,
        "optionD": question.option_d,
        "correctAnswer": question.correct_answer,
        "acceptedVariants": question.accepted_variants,
        "hint": question.hint,
        "explanation": question.explanation,
        "misconceptionTag": question.misconception_tag,
        "marks": question.marks,
        "timeSeconds": question.time_seconds,
        "autoGradable": question.auto_gradable,
        "shuffleOptions": question.shuffle_options,
        "responseFormat": question.response_format,
        "mediaRequired": question.media_required,
        "teacherNote": question.teacher_note,
        "figure": question.figure,
        "figureSvg": figures.svg_for(question),
        "status": question.status,
        "repeatOfId": question.repeat_of_id,
        "qualityStatus": question.quality_status,
        "qualityFlags": json.loads(question.quality_flags) if question.quality_flags else [],
        **_marking_detail(question),
    }


def _marking_detail(question: Question) -> dict:
    """How a measured answer is marked (Phase 4, #164). unitRule is what
    is stored (null: not set); effectiveUnitRule is what marking follows,
    after the Response Format default."""
    rule = marking_rule(question)
    return {
        "answerUnit": question.answer_unit,
        "answerUnitLabel": units.unit_label(question.answer_unit),
        # The unit marking uses, and where it came from: "RECORDED", or
        # "QUESTION" when it was read from the question's wording (13 Oct
        # 2026); null when there is none.
        "effectiveAnswerUnit": rule.answer_unit,
        "effectiveAnswerUnitLabel": units.unit_label(rule.answer_unit),
        "answerUnitSource": rule.unit_source,
        "unitRule": question.unit_rule,
        "effectiveUnitRule": rule.unit_rule,
        "allowUnitConversion": bool(question.allow_unit_conversion),
        "numericTolerance": question.numeric_tolerance,
        "decimalPlaces": question.decimal_places,
        "unitMark": question.unit_mark,
        "markingNotes": marking_notes(question),
        # #237: does the question take a PDF of working or a drawing? What a
        # reviewer chose (null: not chosen), and what the platform follows
        # now with the reason in words.
        "uploadRule": question.upload_rule,
        "effectiveUploadRule": upload_rule_service.effective(question)[0],
        "uploadRuleReason": upload_rule_service.effective(question)[1],
    }


def _persist_quality_results(db: Session, questions: list[Question]) -> None:
    """Runs the free structural + math-pattern checks (question_quality_service.py)
    over `questions` as one batch (duplicate detection needs sibling
    context) and writes the result onto each row. Caller commits."""
    results = run_quality_checks(questions)
    now = datetime.now(timezone.utc)
    for question in questions:
        result = results[question.id]
        question.quality_status = result.status
        question.quality_flags = json.dumps(result.flags) if result.flags else None
        question.quality_checked_at = now


def _refuse_generated(question: Question) -> None:
    """A question made for a school's paper (#166) is not content: it is
    changed only by changing its pattern."""
    if question.origin != "BANK":
        api_error(409, "GENERATED_QUESTION", "This question was made from a pattern for a paper; change the pattern instead.")


def _questions_for_lesson(db: Session, concept_lesson_id: str) -> list[Question]:
    return (
        db.query(Question)
        .filter(Question.concept_lesson_id == concept_lesson_id, Question.origin == "BANK")
        .order_by(Question.code)
        .all()
    )


@router.get("/concept-lessons/{concept_lesson_id}/questions", dependencies=[Depends(require_roles("SUPER_ADMIN"))])
def list_concept_lesson_questions(concept_lesson_id: str, db: Session = Depends(get_db)):
    """The actual content-review surface: full question text, every option,
    the correct answer, and the explanation -- everything a SUPER_ADMIN needs
    to eyeball before moving a question (and therefore, eventually, the
    chapter) toward PUBLISHED. Before this endpoint existed, the studio UI
    only ever showed counts and status badges, so "review" meant clicking
    Approve without ever seeing what was being approved. SUPER_ADMIN only,
    matching every other endpoint in this file that touches unreviewed
    master content.

    Also lazily runs the free quality checks (question_quality_service.py)
    on any question that's never been checked (quality_status UNCHECKED),
    so a reviewer always sees fresh flags without a separate manual step --
    see the recheck endpoint below for forcing a full re-run after a
    verifier improves."""
    lesson = db.get(ConceptLesson, concept_lesson_id)
    if not lesson:
        api_error(404, "NOT_FOUND", "That concept lesson couldn't be found. It may have been removed.")

    questions = _questions_for_lesson(db, concept_lesson_id)
    unchecked = [q for q in questions if q.quality_status == "UNCHECKED"]
    if unchecked:
        _persist_quality_results(db, unchecked)
        db.commit()
    return {"questions": [_question_detail(q) for q in questions]}


@router.post("/concept-lessons/{concept_lesson_id}/questions/recheck-quality", dependencies=[Depends(require_roles("SUPER_ADMIN"))])
def recheck_lesson_question_quality(concept_lesson_id: str, db: Session = Depends(get_db)):
    """Forces a full re-run of the quality checks for every question in this
    lesson, not just UNCHECKED ones -- for after a verifier is fixed/added
    (see question_quality_service.py's changelog-style docstring) or the
    content itself was corrected and re-imported."""
    lesson = db.get(ConceptLesson, concept_lesson_id)
    if not lesson:
        api_error(404, "NOT_FOUND", "That concept lesson couldn't be found. It may have been removed.")

    questions = _questions_for_lesson(db, concept_lesson_id)
    _persist_quality_results(db, questions)
    db.commit()
    return {"questions": [_question_detail(q) for q in questions]}


@router.patch("/questions/{question_id}/status")
def update_question_status(
    question_id: str,
    payload: StatusChangeRequest,
    request: Request,
    user: User = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    question = db.get(Question, question_id)
    if not question:
        api_error(404, "NOT_FOUND", "That question couldn't be found. It may have been removed.")
    _refuse_generated(question)

    requested_status = payload.status.strip().upper()
    _apply_transition(question.status, requested_status, _QUESTION_TRANSITIONS, "Question")

    previous_status = question.status
    if requested_status in question_approval_service.APPROVED_STATUSES:
        question_approval_service.approve(
            question,
            to_status=requested_status,
            user_id=user.id,
            source=question_approval_service.SOURCE_REVIEW_SCREEN,
        )
    else:
        question.status = requested_status
        if previous_status in question_approval_service.APPROVED_STATUSES:
            # A person taking an approved question back for rework. This is the
            # only path that does so, and the stamp is what stops the next batch
            # approval putting it straight back (A-011 part 4, his decision of
            # 23 Nov 2026).
            question_approval_service.send_back(question)
    log_audit_event(
        db,
        "curriculum.question.status_changed",
        user_id=user.id,
        request=request,
        details={"questionId": question.id, "code": question.code, "from": previous_status, "to": requested_status},
    )
    db.commit()
    db.refresh(question)
    return {"id": question.id, "code": question.code, "status": question.status}


class MarkingUpdateRequest(BaseModel):
    """Any of the six marking fields; only those sent are changed, and null
    or an empty string clears one. Values are checked by
    learning_service.clean_marking_fields, the same check the workbook
    import uses."""
    answerUnit: str | None = None
    unitRule: str | None = None
    allowUnitConversion: bool | str | None = None
    numericTolerance: str | int | float | None = None
    # Floats too, so 2.5 reaches the check below and is refused in words,
    # not by the framework's own message.
    decimalPlaces: int | float | str | None = None
    unitMark: int | float | str | None = None
    # #237: "REQUIRED", "OPTIONAL", "NONE", or null to go back to the
    # platform reading the question.
    uploadRule: str | None = None


_MARKING_PAYLOAD_KEYS = {
    "answerUnit": "answer_unit",
    "unitRule": "unit_rule",
    "allowUnitConversion": "allow_unit_conversion",
    "numericTolerance": "numeric_tolerance",
    "decimalPlaces": "decimal_places",
    "unitMark": "unit_mark",
}


@router.get("/marking-units", dependencies=[Depends(require_roles("SUPER_ADMIN"))])
def list_marking_units():
    """The units an Answer Unit can be, for the editor's list."""
    return {
        "units": [
            {"code": unit.code, "kind": unit.kind, "label": unit.plural, "singular": unit.singular}
            for unit in units.UNITS.values()
        ]
    }


@router.patch("/questions/{question_id}/marking")
def update_question_marking(
    question_id: str,
    payload: MarkingUpdateRequest,
    request: Request,
    user: User = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """Sets how a measured answer is marked. Applies to attempts submitted
    from now on; an attempt already marked keeps its marks."""
    question = db.get(Question, question_id)
    if not question:
        api_error(404, "NOT_FOUND", "That question couldn't be found. It may have been removed.")
    _refuse_generated(question)
    # In the form's order, so problems are listed the way the fields are.
    sent = {
        attribute: getattr(payload, name) for name, attribute in _MARKING_PAYLOAD_KEYS.items() if name in payload.model_fields_set
    }
    upload_sent = "uploadRule" in payload.model_fields_set
    if not sent and not upload_sent:
        api_error(422, "NOTHING_TO_CHANGE", "Choose at least one marking setting to change.")
    values, problems = clean_marking_fields(sent) if sent else ({}, [])
    if upload_sent:
        chosen = (payload.uploadRule or "").strip().upper() or None
        if chosen is not None and chosen not in upload_rule_service.RULES:
            problems.append(("uploadRule", "Choose Required, Optional or None for the PDF upload."))
        else:
            values["upload_rule"] = chosen
    if problems:
        field_names = {attribute: name for name, attribute in _MARKING_PAYLOAD_KEYS.items()}
        field_names["uploadRule"] = "uploadRule"
        api_error(
            422,
            "INVALID_MARKING",
            " ".join(sentence for _field, sentence in problems),
            {"fields": [{"field": field_names[field], "in": "body", "issue": sentence} for field, sentence in problems]},
        )

    before = {key: getattr(question, key) for key in values}
    for key, value in values.items():
        setattr(question, key, value)
    changed = {key: {"from": before[key], "to": value} for key, value in values.items() if before[key] != value}
    if changed:
        log_audit_event(
            db,
            "curriculum.question.marking_changed",
            user_id=user.id,
            request=request,
            details={"questionId": question.id, "code": question.code, "changes": changed},
        )
    db.commit()
    db.refresh(question)
    return _question_detail(question)


class BulkApproveRequest(BaseModel):
    includeUnverified: bool = False


class BulkApproveManyRequest(BaseModel):
    chapterIds: list[str] | None = None  # None = every chapter
    includeUnverified: bool = True


def _bulk_approve_questions(
    db: Session,
    questions: list[Question],
    include_unverified: bool,
    *,
    user: User,
    request: Request,
    scope: dict,
    source: str = question_approval_service.SOURCE_BULK,
) -> dict:
    """Advances every question whose quality check allows it straight from
    its current status to APPROVED (DRAFT and SME_REVIEW both walk the
    normal _QUESTION_TRANSITIONS chain, just without a human clicking each
    step) -- the quality gate substitutes for the per-question ceremony,
    it doesn't skip it. A FLAGGED question is NEVER touched by this
    regardless of includeUnverified; that flag exists specifically to force
    a human look. Nor is a question a person has SENT BACK for rework, at
    any status (A-012, 26 Nov 2026): a batch undoing a person's send-back is
    the gap that made A-011 part 4 only half true. Returns transparent
    counts rather than a single number -- Shailesh was explicit that nothing
    should be silently glossed over.

    `source` says which route this run is, for the approval stamp
    question_approval_service writes: the Approve and Publish button by
    default, and publish_courses.py passes its own."""
    unchecked = [q for q in questions if q.quality_status == "UNCHECKED"]
    if unchecked:
        _persist_quality_results(db, unchecked)

    allowed_statuses = {"VERIFIED"} | ({"UNVERIFIED"} if include_unverified else set())

    approved = 0
    skipped_sent_back = 0
    skipped_flagged = 0
    skipped_unverified = 0
    skipped_already_done = 0
    skipped_repeats = 0
    for question in questions:
        if question.repeat_of_id:
            # A repeat stays in the bank as a draft (#234).
            skipped_repeats += 1
            continue
        if question.status in ("APPROVED", "PUBLISHED"):
            skipped_already_done += 1
            continue
        if question_approval_service.is_sent_back(question):
            # A person sent this one back for rework. A batch must not undo
            # that: only a human send-back pulls a question from a live set
            # (A-011 part 4), and re-approving it here would put it back in
            # front of children with nothing in the audit row naming it. It
            # comes back by one click in Curriculum Studio, which clears the
            # stamp.
            skipped_sent_back += 1
            continue
        if question.quality_status == "FLAGGED":
            skipped_flagged += 1
            continue
        if question.quality_status not in allowed_statuses:
            skipped_unverified += 1
            continue
        if question.status == "DRAFT":
            question.status = "SME_REVIEW"
        # Everything that was not going to be approved has been skipped
        # above, so the question is in review by now, whether it started
        # there or was just moved.
        if question_approval_service.approve(
            question, to_status="APPROVED", user_id=user.id, source=source
        ):
            approved += 1
    log_audit_event(
        db,
        "curriculum.question.bulk_approved",
        user_id=user.id,
        request=request,
        details={
            **scope,
            "approvedCount": approved,
            "skippedSentBackCount": skipped_sent_back,
            "skippedFlaggedCount": skipped_flagged,
            "skippedUnverifiedCount": skipped_unverified,
            "skippedAlreadyDoneCount": skipped_already_done,
            "skippedRepeatsCount": skipped_repeats,
        },
    )
    db.commit()
    return {
        "skippedRepeatsCount": skipped_repeats,
        "approvedCount": approved,
        "skippedSentBackCount": skipped_sent_back,
        "skippedFlaggedCount": skipped_flagged,
        "skippedUnverifiedCount": skipped_unverified,
        "skippedAlreadyDoneCount": skipped_already_done,
    }


@router.post("/concept-lessons/{concept_lesson_id}/questions/bulk-approve")
def bulk_approve_lesson_questions(
    concept_lesson_id: str,
    payload: BulkApproveRequest,
    request: Request,
    user: User = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    lesson = db.get(ConceptLesson, concept_lesson_id)
    if not lesson:
        api_error(404, "NOT_FOUND", "That concept lesson couldn't be found. It may have been removed.")
    questions = _questions_for_lesson(db, concept_lesson_id)
    return _bulk_approve_questions(
        db, questions, payload.includeUnverified,
        user=user, request=request,
        scope={"conceptLessonId": lesson.id, "conceptLessonCode": lesson.code},
    )


@router.post("/chapters/{chapter_id}/questions/bulk-approve")
def bulk_approve_chapter_questions(
    chapter_id: str,
    payload: BulkApproveRequest,
    request: Request,
    user: User = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """Same as the per-lesson version, but across every lesson in the
    chapter in one call -- the real answer to "hundreds of questions per
    chapter, reviewing one at a time isn't feasible" (Shailesh, 18 Aug
    2026): the quality gate does the triage, this does the bulk motion."""
    chapter = db.get(Chapter, chapter_id)
    if not chapter:
        api_error(404, "NOT_FOUND", "That chapter couldn't be found. It may have been removed.")
    questions = (
        db.query(Question)
        .join(ConceptLesson, Question.concept_lesson_id == ConceptLesson.id)
        .filter(ConceptLesson.chapter_id == chapter_id, Question.origin == "BANK")
        .order_by(Question.code)
        .all()
    )
    return _bulk_approve_questions(
        db, questions, payload.includeUnverified,
        user=user, request=request,
        scope={"chapterId": chapter.id, "chapterCode": chapter.code},
    )


@router.post("/chapters/questions/bulk-approve")
def bulk_approve_many_chapters(
    payload: BulkApproveManyRequest,
    request: Request,
    user: User = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """One-click approval across many chapters (Shailesh, 11 Nov 2026: approving
    question by question, then chapter by chapter, is laborious). Same gate as
    the per-chapter version -- FLAGGED questions are never touched -- but spans
    every chapter listed (or all of them) in a single call. Archived chapters
    are left alone."""
    query = (
        db.query(Question)
        .join(ConceptLesson, Question.concept_lesson_id == ConceptLesson.id)
        .join(Chapter, ConceptLesson.chapter_id == Chapter.id)
        .filter(Question.origin == "BANK", Chapter.status != "ARCHIVED")
    )
    if payload.chapterIds is not None:
        query = query.filter(Chapter.id.in_(payload.chapterIds))
    questions = query.order_by(Question.code).all()
    return _bulk_approve_questions(
        db, questions, payload.includeUnverified,
        user=user, request=request,
        scope={"chapterIds": payload.chapterIds, "allChapters": payload.chapterIds is None},
    )


# --- CurriculumVersion (year/edition -- SUPER_ADMIN manages these) --------
# The versatility requirement (Shailesh, 18 Aug 2026: "different boards
# change their syllabus from year to year ... flexibility to add and remove
# stuff ... without any sort of issues") lives here: a new syllabus edition
# is a brand-new CurriculumVersion row, imported alongside the old one
# (Chapter's real identity includes curriculum_version_id -- see the Chapter
# model docstring and 7b3d4c9a1f06's migration), never an in-place edit of
# existing chapters. Nothing forces the old edition to be archived the
# moment a new one is created -- a school can keep teaching last year's
# edition until its own ADMIN/SUPER_ADMIN is ready to remap it forward.


def _curriculum_version_summary(version: CurriculumVersion) -> dict:
    return {
        "id": version.id,
        "boardId": version.board_id,
        "code": version.code,
        "label": version.label,
        "status": version.status,
        "effectiveFrom": version.effective_from,
        "effectiveTo": version.effective_to,
        "createdAt": version.created_at.isoformat() if version.created_at else None,
        "updatedAt": version.updated_at.isoformat() if version.updated_at else None,
    }


@router.get("/curriculum-versions", dependencies=[Depends(require_roles("ADMIN", "SUPER_ADMIN"))])
def list_curriculum_versions(
    board_id: str | None = None,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """Open to both roles (read-only, mirrors board-courses) -- an ADMIN
    picking a chapter to map benefits from seeing which edition it belongs
    to, same as the BoardCourse lookup above.

    A school's admin gets published editions only, and no status: an
    edition Krama is still preparing is Krama's review, which a school
    never sees (P4-D10; R4-5, Shailesh's decision, 11 Dec 2026). They can
    only see or map chapters of a published edition anyway. The Super
    Admin gets every edition with its status."""
    query = db.query(CurriculumVersion)
    own_boards = _own_board_ids(db, user)
    if own_boards:
        query = query.filter(CurriculumVersion.board_id.in_(own_boards))
    if board_id:
        query = query.filter(CurriculumVersion.board_id == board_id)
    is_super = user.role == "SUPER_ADMIN"
    if not is_super:
        query = query.filter(CurriculumVersion.status == "PUBLISHED")
    versions = query.order_by(CurriculumVersion.code.desc()).all()
    summaries = [_curriculum_version_summary(v) for v in versions]
    if not is_super:
        for summary in summaries:
            summary.pop("status", None)
    return {"curriculumVersions": summaries}


@router.post("/curriculum-versions")
def create_curriculum_version(
    payload: CurriculumVersionRequest,
    request: Request,
    user: User = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    board = db.get(Board, payload.boardId)
    if not board:
        api_error(404, "NOT_FOUND", "That board couldn't be found.")

    code = payload.code.strip()
    existing = (
        db.query(CurriculumVersion)
        .filter(CurriculumVersion.board_id == board.id, CurriculumVersion.code == code)
        .first()
    )
    if existing:
        api_error(409, "ALREADY_EXISTS", f"This board already has a curriculum version with the code {code}. Please choose a different code.")

    version = CurriculumVersion(
        board_id=board.id,
        code=code,
        label=payload.label.strip(),
        status=payload.status.strip().upper() if payload.status else "DRAFT",
        effective_from=payload.effectiveFrom,
        effective_to=payload.effectiveTo,
    )
    db.add(version)
    log_audit_event(
        db,
        "curriculum.version.created",
        user_id=user.id,
        request=request,
        details={"boardId": board.id, "code": version.code, "label": version.label, "status": version.status},
    )
    db.commit()
    db.refresh(version)
    return _curriculum_version_summary(version)


@router.patch("/curriculum-versions/{version_id}/status")
def update_curriculum_version_status(
    version_id: str,
    payload: StatusChangeRequest,
    request: Request,
    user: User = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    version = db.get(CurriculumVersion, version_id)
    if not version:
        api_error(404, "NOT_FOUND", "That curriculum version couldn't be found.")

    requested_status = payload.status.strip().upper()
    _apply_transition(version.status, requested_status, _CURRICULUM_VERSION_TRANSITIONS, "Curriculum version")
    previous_status = version.status
    version.status = requested_status
    log_audit_event(
        db,
        "curriculum.version.status_changed",
        user_id=user.id,
        request=request,
        details={"versionId": version.id, "code": version.code, "from": previous_status, "to": requested_status},
    )
    db.commit()
    db.refresh(version)
    return _curriculum_version_summary(version)


# --- BoardCourse (read-only lookup, for the mapping form) -----------------


@router.get("/board-courses")
def list_board_courses(
    board_id: str | None = None,
    class_level_id: str | None = None,
    discipline_id: str | None = None,
    _user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """Just enough to populate a "which course am I mapping into" dropdown --
    no status filtering here, unlike chapters. A board course is a container
    label ("CBSE Class 5 Mathematics"), not itself student-facing content,
    so there's nothing for a school ADMIN to be shielded from.

    board_id/class_level_id/discipline_id let the mapping form narrow this
    down as Board -> Class -> Subject filters are applied (19 Aug 2026) --
    discipline_id joins through CourseDisciplineMap since a BoardCourse can
    span more than one discipline (e.g. a combined "Science" course covering
    Physics/Chemistry/Biology)."""
    query = (
        db.query(BoardCourse, Board, ClassLevel)
        .join(Board, BoardCourse.board_id == Board.id)
        .join(ClassLevel, BoardCourse.class_level_id == ClassLevel.id)
    )
    own_boards = _own_board_ids(db, _user)
    if own_boards:
        query = query.filter(BoardCourse.board_id.in_(own_boards))
    if board_id:
        query = query.filter(BoardCourse.board_id == board_id)
    if class_level_id:
        query = query.filter(BoardCourse.class_level_id == class_level_id)
    if discipline_id:
        query = query.join(
            CourseDisciplineMap, CourseDisciplineMap.board_course_id == BoardCourse.id
        ).filter(CourseDisciplineMap.discipline_id == discipline_id)
    rows = query.order_by(ClassLevel.display_order, BoardCourse.display_name).all()
    return {
        "boardCourses": [
            {
                "id": board_course.id,
                "code": board_course.code,
                "displayName": board_course.display_name,
                "boardId": board.id,
                "boardCode": board.code,
                "boardName": board_label(board.code, board.display_name),
                "classLevelId": class_level.id,
                "classLevelCode": class_level.code,
                "classLevelDisplayName": class_level.display_name,
            }
            for board_course, board, class_level in rows
        ]
    }


# --- Board / Discipline (read-only lookups, for the cascading filters) ----


@router.get("/boards", dependencies=[Depends(require_roles("ADMIN", "SUPER_ADMIN"))])
def list_boards(
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """Powers the "Board" filter step of Board -> Class -> Subject -> Chapter
    (19 Aug 2026). Open to both roles, same as board-courses -- a board name
    (CBSE/ICSE) isn't sensitive."""
    boards = db.query(Board).order_by(Board.display_name).all()
    own_boards = _own_board_ids(db, user)
    if own_boards:
        boards = [b for b in boards if b.id in own_boards]
    # One name for the board everywhere (#244), and it is the one people know
    # (P4-D9, Phase 4 Batch 3): "ICSE" in every login. The stored code stays
    # CISCE; this reverses #244's "CISCE in the Board filter".
    return {"boards": [{"id": b.id, "code": b.code, "name": board_label(b.code, b.display_name)} for b in boards]}


@router.get("/disciplines", dependencies=[Depends(require_roles("ADMIN", "SUPER_ADMIN"))])
def list_disciplines(db: Session = Depends(get_db)):
    """Powers the "Subject" filter step (19 Aug 2026) -- Discipline is the
    real "Subject" concept in this schema (see curriculum.py's module
    docstring), not BoardCourse. Open to both roles for the same reason as
    /boards and /board-courses: a subject name carries nothing to shield a
    school ADMIN from."""
    disciplines = db.query(Discipline).order_by(Discipline.display_name).all()
    return {
        "disciplines": [
            {"id": d.id, "code": d.code, "displayName": d.display_name, "subjectGroupId": d.subject_group_id}
            for d in disciplines
        ]
    }


# --- School (read-only lookup, SUPER_ADMIN only, for the school picker) ---


@router.get("/schools", dependencies=[Depends(require_roles("SUPER_ADMIN"))])
def list_schools(includeSuspended: bool = False, db: Session = Depends(get_db)):
    """Lets a SUPER_ADMIN pick which school to map a chapter into, from one
    session, without needing a second ADMIN login for that school. Deliberately
    SUPER_ADMIN-only -- a school's own ADMIN must still never be able to see
    another school exists at all, let alone browse it (blueprint Section 6.4:
    "a school coordinator cannot ... view another school")."""
    # includeSuspended (#211): People and Classes & Sections still open a
    # suspended school, so its people can be managed while nobody can sign in.
    query = db.query(School)
    if not includeSuspended:
        query = query.filter(School.is_active.is_(True))
    schools = query.order_by(School.is_active.desc(), School.name).all()
    return {
        "schools": [
            {
                "id": school.id,
                "name": school.name,
                "board": school.board,
                # What people read (P4-D9), and the boards its calendar may
                # take chapters from, so the Super Admin's Add to Calendar
                # offers only those (null: no board saved, any board).
                "boardName": board_label(school.board) or None,
                "boardIds": sorted(school_board_ids_strict(db, school)) if (school.board or "").strip() else None,
                "city": school.city,
                "isActive": school.is_active,
            }
            for school in schools
        ]
    }


# --- SchoolCurriculumMap ---------------------------------------------------


def _class_code_for_map(db: Session, board_course: BoardCourse | None, class_name: str | None) -> str | None:
    """The class a calendar entry is for, stored the one way everything else
    reads it: as the class level's CODE ("5"), never its display name
    ("Class 5").

    A student's class is stored as the code (routes_roster.py), an
    assignment finds its students by the code (learning_service.py), and the
    teacher's Assign screen matches a chapter to the teacher's sections by
    the code. Until 3 Oct 2026 the map form sent the display name, so a
    chapter mapped from the screen could be stored as "Class 5": it read
    "Class Class 5" wherever a screen put "Class" in front, matched none of
    the teacher's sections, and could be mapped a second time beside an
    entry stored as "5". The form now sends the code; this makes the server
    say the same whatever a caller sends, and migration a4d7e2c9b130 brought
    the rows already stored into line.

    The course's own class level is tried first, then the rest in their
    display order (so the answer is the same on every call). A name that is
    no class level's code or name is kept as typed: a school may label a
    class in its own way.
    """
    name = (class_name or "").strip()
    if not name:
        return None
    wanted = name.casefold()
    own = db.get(ClassLevel, board_course.class_level_id) if board_course else None
    levels = [own] if own else []
    levels += [
        level
        for level in db.query(ClassLevel).order_by(ClassLevel.display_order, ClassLevel.code).all()
        if not own or level.id != own.id
    ]
    for level in levels:
        if wanted in {(level.code or "").casefold(), (level.display_name or "").casefold()}:
            return level.code
    return name


@router.post("/school-curriculum-maps")
def create_school_curriculum_map(
    payload: SchoolCurriculumMapRequest,
    request: Request,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    school_id = _resolve_school_id(db, user, payload.schoolId)

    # A school's ADMIN: a chapter it can't see (unpublished, an edition not
    # rolled out, another board's) reads exactly like a made-up id, the same
    # rule and sentence as get_chapter (NEW-G6-1). Before, the answer said
    # why, which confirmed the chapter exists.
    chapter = _chapter_a_school_admin_may_see(db, user, payload.chapterId)
    if not chapter:
        api_error(404, "NOT_FOUND", CHAPTER_NOT_FOUND)
    # A SUPER_ADMIN keeps the precise answer. They may map a published
    # chapter of an edition not rolled out yet, deliberately, in case
    # pre-provisioning a school ahead of a rollout is ever a real need.
    if chapter.status != "PUBLISHED":
        api_error(409, "CHAPTER_NOT_PUBLISHED", "Only a published chapter can be added to a school's calendar.")

    board_course = db.get(BoardCourse, payload.boardCourseId)
    own_boards = _own_board_ids(db, user)
    if not board_course or (own_boards and board_course.board_id not in own_boards):
        api_error(404, "NOT_FOUND", "That subject couldn't be found for this board and class.")
    if user.role == "SUPER_ADMIN":
        # One board's chapter can't go on another board's school (found at
        # Phase 4 Batch 3 PLAN): its teachers would be offered a chapter of
        # a syllabus the school doesn't follow. A school with no board saved
        # has nothing to check against.
        school = db.get(School, school_id)
        if (school.board or "").strip():
            allowed = school_board_ids_strict(db, school)
            chapter_course = db.get(BoardCourse, chapter.board_course_id) if chapter.board_course_id else None
            wrong = next((c for c in (chapter_course, board_course) if c and c.board_id not in allowed), None)
            if wrong:
                theirs = board_label(wrong.board.code, wrong.board.display_name)
                ours = board_label(school.board)
                article = "an" if theirs[:1].upper() in "AEIOU" else "a"
                ours_article = "an" if ours[:1].upper() in "AEIOU" else "a"
                api_error(
                    422,
                    "VALIDATION_ERROR",
                    f"That chapter is {article} {theirs} chapter, and {school.name} follows {ours}. "
                    f"Choose {ours_article} {ours} chapter for it.",
                )
    # A chapter goes on the calendar under its own subject and class
    # (NEW-P4B3-3, 11 Dec 2026): an entry under another course would offer
    # it to the wrong class's teachers. The screen always sends the
    # chapter's own course; this refuses anything else sent to the API.
    if chapter.board_course_id and board_course.id != chapter.board_course_id:
        api_error(
            422,
            "VALIDATION_ERROR",
            "That chapter belongs to another subject or class. Choose it under its own subject.",
        )

    _validate_teacher_in_school(db, payload.teacherId, school_id)

    class_name = _class_code_for_map(db, board_course, payload.className)
    existing = (
        db.query(SchoolCurriculumMap)
        .filter(
            SchoolCurriculumMap.school_id == school_id,
            SchoolCurriculumMap.chapter_id == chapter.id,
            SchoolCurriculumMap.class_name == class_name,
        )
        .first()
    )
    if existing:
        api_error(409, "ALREADY_MAPPED", "This chapter is already in the calendar for this class.")

    mapping = SchoolCurriculumMap(
        school_id=school_id,
        board_course_id=board_course.id,
        chapter_id=chapter.id,
        class_name=class_name,
        teacher_id=payload.teacherId,
        planned_start_date=payload.plannedStartDate,
        planned_end_date=payload.plannedEndDate,
        textbook_reference=payload.textbookReference,
        sequence=payload.sequence,
    )
    db.add(mapping)
    log_audit_event(
        db,
        "curriculum.school_map.created",
        user_id=user.id,
        request=request,
        details={"schoolId": school_id, "chapterId": chapter.id, "className": mapping.class_name},
    )
    db.commit()
    db.refresh(mapping)
    return _map_summary(mapping, chapter)


@router.get("/school-curriculum-maps")
def list_school_curriculum_maps(
    schoolId: str | None = None,
    className: str | None = None,
    boardCourseId: str | None = None,
    # TEACHER added 20 Aug 2026 (Phase 3): the teacher Assign workspace
    # needs a read-only way to see which chapters are mapped into their own
    # school's calendar -- see _resolve_school_id_for_read's docstring.
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN", "TEACHER")),
    db: Session = Depends(get_db),
):
    school_id = _resolve_school_id_for_read(db, user, schoolId)
    query = db.query(SchoolCurriculumMap).filter(SchoolCurriculumMap.school_id == school_id)
    if className:
        # Asked for by code or by name, answered by code: what is stored.
        query = query.filter(SchoolCurriculumMap.class_name == _class_code_for_map(db, None, className))
    if boardCourseId:
        query = query.filter(SchoolCurriculumMap.board_course_id == boardCourseId)
    mappings = query.order_by(SchoolCurriculumMap.sequence).all()
    chapters = {
        c.id: c
        for c in db.query(Chapter).filter(Chapter.id.in_([m.chapter_id for m in mappings])).all()
    }
    return {"schoolCurriculumMaps": [_map_summary(m, chapters.get(m.chapter_id)) for m in mappings]}


@router.patch("/school-curriculum-maps/{map_id}")
def reschedule_school_curriculum_map(
    map_id: str,
    payload: SchoolCurriculumMapRescheduleRequest,
    request: Request,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """Adjusts an existing mapping's dates/teacher/reference in place --
    the actual fix for "schedules slip because of holidays, elections,
    festivals, health closures, ..." (Shailesh, 19 Aug 2026) isn't a
    finer-grained mapping key, it's this: a two-click edit instead of
    deleting the mapping and recreating it from scratch. Only the fields
    present in the payload are touched; anything omitted is left as-is."""
    mapping = db.get(SchoolCurriculumMap, map_id)
    if not mapping:
        api_error(404, "NOT_FOUND", MAPPING_NOT_FOUND)
    # Another school's calendar entry reads exactly like a made-up id --
    # see _resolve_school_id's docstring.
    _resolve_school_id(db, user, mapping.school_id, not_found_message=MAPPING_NOT_FOUND)

    changes: dict = {}
    if payload.teacherId is not None:
        _validate_teacher_in_school(db, payload.teacherId, mapping.school_id)
        changes["teacherId"] = {"from": mapping.teacher_id, "to": payload.teacherId}
        mapping.teacher_id = payload.teacherId
    if payload.plannedStartDate is not None:
        changes["plannedStartDate"] = {"from": mapping.planned_start_date, "to": payload.plannedStartDate}
        mapping.planned_start_date = payload.plannedStartDate
    if payload.plannedEndDate is not None:
        changes["plannedEndDate"] = {"from": mapping.planned_end_date, "to": payload.plannedEndDate}
        mapping.planned_end_date = payload.plannedEndDate
    if payload.textbookReference is not None:
        changes["textbookReference"] = {"from": mapping.textbook_reference, "to": payload.textbookReference}
        mapping.textbook_reference = payload.textbookReference
    if payload.sequence is not None:
        changes["sequence"] = {"from": mapping.sequence, "to": payload.sequence}
        mapping.sequence = payload.sequence

    if changes:
        log_audit_event(
            db,
            "curriculum.school_map.rescheduled",
            user_id=user.id,
            request=request,
            details={"mapId": mapping.id, "schoolId": mapping.school_id, "changes": changes},
        )
        db.commit()
        db.refresh(mapping)
    return _map_summary(mapping)


@router.delete("/school-curriculum-maps/{map_id}")
def delete_school_curriculum_map(
    map_id: str,
    request: Request,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    mapping = db.get(SchoolCurriculumMap, map_id)
    if not mapping:
        api_error(404, "NOT_FOUND", MAPPING_NOT_FOUND)
    # Another school's calendar entry reads exactly like a made-up id --
    # see _resolve_school_id's docstring.
    _resolve_school_id(db, user, mapping.school_id, not_found_message=MAPPING_NOT_FOUND)
    log_audit_event(
        db,
        "curriculum.school_map.deleted",
        user_id=user.id,
        request=request,
        details={"mapId": mapping.id, "schoolId": mapping.school_id, "chapterId": mapping.chapter_id},
    )
    db.delete(mapping)
    db.commit()
    return {"deleted": True}


# --- repeated questions (#234) -----------------------------------------------------------------


def _repeats_payload(db: Session, chapter: Chapter) -> dict:
    kept_by_id: dict[str, Question] = {}
    repeats = (
        db.query(Question)
        .join(ConceptLesson, Question.concept_lesson_id == ConceptLesson.id)
        .filter(ConceptLesson.chapter_id == chapter.id, Question.origin == "BANK", Question.repeat_of_id.isnot(None))
        .order_by(Question.code)
        .all()
    )
    ids = {q.repeat_of_id for q in repeats}
    if ids:
        kept_by_id = {q.id: q for q in db.query(Question).filter(Question.id.in_(ids)).all()}
    return {
        "chapterId": chapter.id,
        "chapterTitle": chapter.title,
        "count": len(repeats),
        "repeats": [
            {
                "id": q.id,
                "code": q.code,
                "stem": q.stem,
                "correctAnswer": q.correct_answer,
                "status": q.status,
                "keptId": q.repeat_of_id,
                "keptCode": kept_by_id[q.repeat_of_id].code if q.repeat_of_id in kept_by_id else None,
            }
            for q in repeats
        ],
    }


@router.get("/chapters/{chapter_id}/repeats", dependencies=[Depends(require_roles("SUPER_ADMIN"))])
def list_chapter_repeats(chapter_id: str, db: Session = Depends(get_db)):
    """The questions in this chapter flagged as repeats of an earlier one:
    still in the bank, left out of practice sets and of bulk approval."""
    chapter = db.get(Chapter, chapter_id)
    if not chapter:
        api_error(404, "NOT_FOUND", "That chapter couldn't be found. It may have been removed.")
    return _repeats_payload(db, chapter)


@router.post("/chapters/{chapter_id}/repeats/scan")
def scan_chapter_repeats(
    chapter_id: str,
    request: Request,
    user: User = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """Finds the repeats in this chapter again and updates the flags, after
    content was changed. Safe to run again."""
    chapter = db.get(Chapter, chapter_id)
    if not chapter:
        api_error(404, "NOT_FOUND", "That chapter couldn't be found. It may have been removed.")
    report = repeat_service.process_chapter(db, chapter, apply=True)
    log_audit_event(
        db,
        "curriculum.repeats.scanned",
        user_id=user.id,
        request=request,
        details={"chapterId": chapter.id, "repeats": report.repeats, "newlyFlagged": report.newly_flagged, "cleared": report.cleared},
    )
    db.commit()
    return _repeats_payload(db, chapter)
