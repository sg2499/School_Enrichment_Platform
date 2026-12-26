"""Phase 3 (Five-day learning loop) service layer: turning Phase 2's
Question bank into deliverable LearningActivity units, and the
Assignment -> AssignmentTarget -> Attempt -> AttemptAnswer -> Evaluation
lifecycle blueprint Section 8 describes.

Three responsibilities live here, matching the module's three main entry
points:

1. `generate_activities_for_chapter` -- one-time (per chapter) ingestion:
   groups a chapter's already-imported Questions by their existing
   assignment_code (Phase 2's descriptive-only field, see
   app.models.curriculum's module docstring) into real, FK-linked
   LearningActivity + LearningActivityQuestion rows. See
   `classify_assignment_code`'s docstring for exactly how each real
   assignment_code (verified against Chapter 1's real Assignment Plan
   sheet) maps to an activity_type.

2. `create_assignment` -- a teacher assigns a PUBLISHED LearningActivity to
   a class and/or specific student(s), materializing one AssignmentTarget
   per student (blueprint Section 6.3).

3. `start_attempt` / `save_answer` / `submit_attempt` -- the actual student
   attempt lifecycle, ending in `grade_answer`-based auto-marking and an
   Evaluation rollup (blueprint Section 8.1).

Auto-marking (`grade_answer`) covers exactly the response shapes Chapter 1's
real content actually uses (verified via
`Content/CBSE_Class_5_Chapter_1.xlsx`'s Question Bank sheet: 348 Numeric
Entry, 125 Single Select, 17 Text Entry, 5 Ordering, 4 Constructed Response,
1 Multi Select out of 500) -- Single/Multi Select (option-letter matching),
Numeric Entry/Text Entry (normalized value matching against correct_answer
or any `|`-separated accepted_variants, mirroring
question_quality_service.py's own `_normalize_answer_numbers` convention --
plus, since 20 Aug 2026, a numeric-equivalence fallback via `_numeric_value`
so thousands-separator commas, a stray currency symbol or common unit label,
a leading '+', or decimal-precision differences on an otherwise-correct
numeric blank can never flip a right answer to wrong), and Ordering
(semicolon-separated sequence matching, same per-blank tolerance). This is
deliberately NOT the client's full measurement/unit-tolerance rule set
(Section 7 item 5 of PROJECT_REFERENCE.md's clarifications: separate
number/unit scoring, accepted unit-name variants, unit conversion, per-
question rounding/tolerance, and partial credit for a missing required
unit) -- that precise a numeric/unit evaluation engine, with real per-
question tolerance/rounding config and partial-credit rules, is real,
further Phase 3/4 work of its own, tracked separately, not silently
assumed done here. `_numeric_value`'s unit stripping is a small, curated,
best-effort vocabulary meant only to stop legitimate formatting variants
from being marked wrong -- not a substitute for that spec.
Anything grade_answer can't confidently score (auto_gradable=False, or a
question_type it doesn't recognise, e.g. Constructed Response) returns
(None, None) rather than guessing -- the same "don't guess" discipline
question_quality_service.py's math verifiers already established.
"""
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.orm import Session

from app.core.errors import api_error
from app.models import (
    Assignment,
    AssignmentTarget,
    Attempt,
    AttemptAnswer,
    Chapter,
    ClassLevel,
    ConceptLesson,
    Evaluation,
    LearningActivity,
    LearningActivityQuestion,
    Question,
    School,
    Student,
    Teacher,
)
from app.services import units, upload_rule_service
from app.services.unit_reader import answer_unit_from_question

# --- Phase 3 ingestion: Question.assignment_code -> LearningActivity -------

# Verified against Chapter 1's real Assignment Plan sheet (see
# learning.py's module docstring for the full reasoning). Order matters:
# first match wins, and patterns are deliberately specific (fullmatch, not
# search) so an unrecognised future code is skipped rather than
# mis-classified -- see classify_assignment_code's own docstring.
_CODE_PATTERNS: tuple[tuple[re.Pattern, str, bool], ...] = (
    (re.compile(r"^CH\d+-DIAG(-B)?$"), "PREREQUISITE_CHECK", False),
    (re.compile(r"^CH\d+-P\d+$"), "CORE_PRACTICE", False),
    (re.compile(r"^CH\d+-X[AB]-S\d+$"), "EXTRA_PRACTICE", False),
    (re.compile(r"^CH\d+-REM-S\d+$"), "REMEDIATION", False),
    (re.compile(r"^CH\d+-ADV-S\d+$"), "CHALLENGE", False),
    (re.compile(r"^CH\d+-MASTERY$"), "CHAPTER_MASTERY", True),
    (re.compile(r"^CH\d+-CASE$"), "CASE_STUDY", True),
)

# The five-day sets of the ICSE-style content (ICSE Class 5, and both boards'
# Class 7): L01-D1A .. L01-D5E, five days of five forms, 20 questions each,
# across every skill of the lesson, so each set belongs to the chapter, not to
# one skill (#234). The day names the stage and so the set's type.
_DAY_CODE = re.compile(r"^L\d+-D([1-5])([A-E])$")
_DAY_SETS = {
    1: ("PREREQUISITE_CHECK", "Diagnostic"),
    2: ("CORE_PRACTICE", "Guided Practice"),
    3: ("FLUENCY", "Fluency"),
    4: ("APPLICATION", "Application"),
    5: ("CHALLENGE", "Mastery"),
}


def day_set_parts(code: str | None) -> tuple[int, str] | None:
    """(day, form letter) for an L..-D..-style code, else None."""
    match = _DAY_CODE.match((code or "").strip())
    return (int(match.group(1)), match.group(2)) if match else None

# See learning.py's module docstring paragraph on pacing_day for the full
# rationale, including the honest gap (no per-skill "Day 5 short final
# check" content exists in the real data yet -- CHALLENGE is the closest
# real fit for an optional Day 5 slot, not a claim that it IS one).
DEFAULT_PACING_DAY = {
    "PREREQUISITE_CHECK": 1,
    "CONCEPT_SIMPLE": 1,
    "CORE_PRACTICE": 2,
    "CASE_STUDY": 3,
    "REMEDIATION": 4,
    "EXTRA_PRACTICE": 4,
    "CHALLENGE": 5,
    "CHAPTER_MASTERY": None,
}

_TITLE_SUFFIX = {
    "PREREQUISITE_CHECK": "Prerequisite Check",
    "CORE_PRACTICE": "Core Practice",
    "EXTRA_PRACTICE": "Extra Practice",
    "REMEDIATION": "Remediation",
    "CHALLENGE": "Challenge",
    "CASE_STUDY": "Case Study",
    "CHAPTER_MASTERY": "Chapter Mastery",
    "FLUENCY": "Fluency",
    "APPLICATION": "Application",
}


def activity_title(subject: str, activity_type: str, assignment_code: str | None) -> str:
    """The name a set carries, so no two sets of one skill read the same.

    A skill has one Core Practice, Remediation and Challenge set, but two
    Extra Practice sets (codes -XA- and -XB-) and two Prerequisite Checks
    (DIAG and DIAG-B). Those pairs are told apart by a letter, A or B, so a
    teacher choosing one, or a student seeing both on My Progress, can tell
    them apart."""
    suffix = _TITLE_SUFFIX[activity_type]
    code = (assignment_code or "").strip()
    letter = None
    if activity_type == "EXTRA_PRACTICE":
        match = re.search(r"-X([AB])-", code)
        letter = match.group(1) if match else None
    elif activity_type == "PREREQUISITE_CHECK":
        letter = "B" if code.endswith("-B") else "A"
    return f"{subject} — {suffix}" + (f" {letter}" if letter else "")


def classify_assignment_code(code: str) -> tuple[str | None, bool]:
    """Returns (activity_type, is_chapter_scoped) for a real
    Question.assignment_code, or (None, False) for a code that doesn't match
    any recognised real pattern -- callers must skip those, not guess."""
    if not code:
        return None, False
    day_set = day_set_parts(code)
    if day_set:
        return _DAY_SETS[day_set[0]][0], True
    for pattern, activity_type, chapter_scoped in _CODE_PATTERNS:
        if pattern.match(code.strip()):
            return activity_type, chapter_scoped
    return None, False


# The question statuses that count as cleared for release: a human has
# approved the question. `routes_curriculum_admin.py` imports this rather
# than keeping its own copy. `scripts/publish_courses.py` still has its own
# inline copy of these two names.
READY_QUESTION_STATUSES = {"APPROVED", "PUBLISHED"}

# A-011, 25 Nov 2026: a question a person has deliberately sent back for
# rework is withdrawn from the live sets that hold it, so no child is marked
# against a key that has been rejected.
#
# Only a send-back, and deliberately nothing else. Shailesh's decision of
# 23 Nov (#251, part 4): an automatic FLAGGED from Re-run Checks does NOT
# withdraw a question, because the checker has false positives and should
# not take questions out from under children -- those are reported to him
# instead.
#
# Corrected 26 Nov 2026. This block used to justify the narrow filter with
# "production holds 4,828 questions that are not approved, and pulling all of
# them at once would empty live sets in front of a real school". The second
# half of that was wrong and was disproved the next day: all 4,828 are DRAFT
# in published CHAPTERS and not one of them is in a set at all (measured
# 25 Nov 19:34 IST, and again 26 Nov 19:11 IST over sets of every status).
# The first half stands -- a filter of "not APPROVED" would also have hidden
# every PUBLISHED question, which is why READY_QUESTION_STATUSES holds both.
WITHDRAWN_QUESTION_STATUSES = {"SME_REVIEW"}


def withdrawn_question_clause():
    """Whether a question has been pulled from a live set, as SQL.

    The one rule, read by every caller below, so A-011's own guarantee --
    one place decides what a set contains -- stays true (#261, 26 Nov 2026).

    A question is withdrawn when a PERSON sent it back for rework, and only
    then. Two halves, because one is not enough:

      * `status in WITHDRAWN_QUESTION_STATUSES` -- a send-back still sitting
        in review. That was the whole rule until today.
      * `sent_back_at is not null` -- A-012's stamp. `_QUESTION_TRANSITIONS`
        allows SME_REVIEW -> DRAFT, and the status rule alone lost the
        question at that step: it walked back out of the filter and was
        served to children again, unapproved, with nobody having approved it.
        The stamp survives the move to Draft by design, so it does not.

    Deliberately NOT a whitelist of APPROVED and PUBLISHED, which is what
    every publishing gate uses (READY_QUESTION_STATUSES). A whitelist would
    also hide questions no person ever rejected, and until A-035 lands a
    workbook re-import can set a live question to Draft on its own -- which
    would hand a spreadsheet the power to take a question away from a class.
    His decision of 23 Nov 2026 (#251, A-011 part 4) is that only a human
    send-back does that. Shailesh chose this shape on 26 Nov over the
    whitelist for that reason.

    One route this does NOT cover, and it is not serve-time's to cover: a
    question that was never approved reaching a live set at all. #262 and
    A-035 can do it, and so can A-019 demoting an assigned set back to Draft
    (a Draft set's top-up takes everything, and `create_assignment` checks
    PUBLISHED only when the assignment is created, never again). Those are
    fixed where they happen.
    """
    return or_(
        Question.status.in_(WITHDRAWN_QUESTION_STATUSES),
        Question.sent_back_at.isnot(None),
    )


# The floor a set must still clear once a question has been withdrawn. Below
# it the set is held rather than served thin (#251, part 1). The same number
# scripts/check_set_sizes.py defaults to; a set that was always small is not
# held, because nothing was taken from it.
MIN_SET_SIZE = 10


def set_is_frozen(db: Session, learning_activity_id: str) -> bool:
    """A set that has been assigned takes no new questions -- the one rule,
    used everywhere a set might be added to (A-019, 30 Nov 2026).

    Any assignment row counts, whatever the assignment's status and whatever
    the SET's status. That includes an assignment for one child: a child's
    own self-practice (`progress_service`) and a teacher's Foundation Repair
    (`foundation_repair_service`) both go through `create_assignment`. A child
    part-way through a set on their own must not have it change under them
    either. Until 30 Nov the rule was "published AND assigned", so
    a set demoted to Draft by size after it was assigned
    (check_set_sizes.py --demote, publish_courses.py) stopped being frozen --
    and a Draft set takes every question in its group, approved or not, while
    anyone it was assigned to goes on being served whatever is linked to it. Reproduced on
    Postgres: a 9-question set assigned to 5A, demoted, topped up, served a
    Draft question to the class.

    A set can only be unpublished AND assigned through demotion: the one place
    an Assignment is created (`create_assignment`) refuses an unpublished set.
    So widening the rule to every status freezes exactly the demoted sets and
    changes nothing for any other.

    `apply_content_edits.py` reads this too, to tell the person running an
    edit whether a new question can reach a set; the two must never disagree."""
    return (
        db.query(Assignment.id).filter(Assignment.learning_activity_id == learning_activity_id).first()
        is not None
    )


def top_up_activity(db: Session, activity: LearningActivity, group_questions: list[Question]) -> int:
    """Adds questions that belong to an existing set but are not in it yet
    (fresh replacements loaded later for repeated questions, #240).

    A set that has been assigned is left alone, whatever its status
    (`set_is_frozen`, A-019): a child may be part-way through it. A draft set
    nobody has been given, or a published one nobody has been given yet, is
    topped up and its questions put in skill order.

    A published set takes in ready questions only (A-001, 22 Nov 2026). A
    teacher can assign a published set at any moment, so a question added
    here that nobody has approved would reach a child without ever passing
    the approval gate -- and nothing demotes a published set afterwards. A
    draft set still takes everything, because `_release_chapter_content`
    will not publish it while any of its questions is unready. A question
    held back here is added by the next top-up once it is approved, so a
    fresh replacement is deferred, never lost.

    The status is read from the loaded objects, not re-queried: the session
    runs with autoflush off (see publish_courses.py), so an approval made a
    moment earlier in the same transaction is visible here but not yet in
    the database.
    Returns how many were added."""
    if set_is_frozen(db, activity.id):
        return 0
    linked = {
        qid for (qid,) in db.query(LearningActivityQuestion.question_id)
        .filter(LearningActivityQuestion.learning_activity_id == activity.id).all()
    }
    fresh = [q for q in group_questions if q.id not in linked]
    if activity.status == "PUBLISHED":
        fresh = [q for q in fresh if q.status in READY_QUESTION_STATUSES]
    if not fresh:
        return 0
    for question in fresh:
        db.add(LearningActivityQuestion(learning_activity_id=activity.id, question_id=question.id, sequence=0))
    db.flush()
    rows = (
        db.query(LearningActivityQuestion, Question, ConceptLesson)
        .join(Question, LearningActivityQuestion.question_id == Question.id)
        .join(ConceptLesson, Question.concept_lesson_id == ConceptLesson.id)
        .filter(LearningActivityQuestion.learning_activity_id == activity.id)
        .all()
    )
    rows.sort(key=lambda r: (r[2].sequence or 0, r[1].code))
    for i, (link, _q, _l) in enumerate(rows, start=1):
        link.sequence = i
    activity.estimated_minutes = max(len(rows) * 2, 5)
    return len(fresh)


def evaluation_mode_for(questions) -> str:
    """How a set is marked, from the questions actually in it (#268).

    Blueprint Section 7.3's EvaluationMode: AUTO when the platform marks
    every answer, MANUAL when a teacher marks every one, HYBRID when a set
    holds both. Until 25 Nov 2026 this was hardcoded "AUTO" for every set
    generated, so "Measurement — Mastery E" -- twenty Constructed Response
    questions, every one of them hand-marked -- reported itself as
    automatically marked.

    Nothing reads the field today, which is why this was wrong for so long
    without anyone noticing, and why fixing it changes no behaviour. It is
    fixed because the first thing that does read it would read it wrong:
    a teacher being told a 60-mark hand-marked set is "AUTO" is a worse
    mistake than an empty field.
    """
    marked_by_teacher = [upload_rule_service.teacher_marked(q) for q in questions]
    if all(marked_by_teacher):
        return "MANUAL"
    if any(marked_by_teacher):
        return "HYBRID"
    return "AUTO"


def generate_activities_for_chapter(db: Session, chapter: Chapter, created_by_user_id: str | None) -> list[LearningActivity]:
    """Idempotent: re-running this after new questions are added to a
    chapter only creates activities for (assignment_code, concept_lesson)
    combinations that don't already have one -- existing activities and
    their question links are left untouched, mirroring
    curriculum_import_service.py's own idempotent-seed convention.

    Chapter-scoped activity_types collapse every matching question --
    regardless of which skill it is tagged against -- into ONE activity for
    the whole chapter, leaving concept_lesson_id NULL. Which codes those are
    is decided by classify_assignment_code's second return value, and there
    are TWO families of them, not one:

      * CHAPTER_MASTERY and CASE_STUDY (see learning.py's module docstring
        for why: the real MASTERY code is structurally identical to DIAG,
        one item per skill, but plays the opposite role); and
      * ALL FIVE day-set types -- PREREQUISITE_CHECK, CORE_PRACTICE,
        FLUENCY, APPLICATION and CHALLENGE -- when they arrive as the
        ICSE-style L01-D1A..D5E codes handled by _DAY_SETS, because each of
        those sets spans every skill of the lesson and so belongs to the
        chapter rather than to one skill (#234).

    Only the remaining codes group by (assignment_code, concept_lesson_id),
    which for the real data reproduces one activity per skill per code
    (Chapter 1's own per-skill P0X/XA/XB/REM/ADV sets are each already
    entirely one skill).

    This paragraph used to name only CHAPTER_MASTERY and CASE_STUDY and say
    "every other activity_type groups by (assignment_code,
    concept_lesson_id)". That was written before #234 added the day sets and
    was never updated, so it read as though a CORE_PRACTICE set always
    carries a lesson id. It does not: on production 1,141 published sets
    carry NULL, and this docstring is what first made that look like a data
    defect rather than the design (#272). The live consequence, documented
    here because the two belong together: Foundation Repair --
    compute_concept_mastery, _find_rescue_activity and PrerequisiteLink --
    matches a SPECIFIC concept_lesson_id, so it cannot see a chapter-scoped
    set at all.
    """
    questions = (
        db.query(Question)
        .join(ConceptLesson, Question.concept_lesson_id == ConceptLesson.id)
        .filter(
            ConceptLesson.chapter_id == chapter.id,
            Question.origin == "BANK",
            # A repeat stays in the bank but never goes into a set (#234).
            Question.repeat_of_id.is_(None),
        )
        .all()
    )

    groups: dict[tuple[str, str | None], list[Question]] = {}
    activity_types: dict[tuple[str, str | None], str] = {}
    for question in questions:
        activity_type, chapter_scoped = classify_assignment_code(question.assignment_code)
        if not activity_type:
            continue
        key = (question.assignment_code, None if chapter_scoped else question.concept_lesson_id)
        groups.setdefault(key, []).append(question)
        activity_types[key] = activity_type

    created: list[LearningActivity] = []
    for (assignment_code, concept_lesson_id), group_questions in groups.items():
        activity_type = activity_types[(assignment_code, concept_lesson_id)]
        existing = (
            db.query(LearningActivity)
            .filter(
                LearningActivity.chapter_id == chapter.id,
                LearningActivity.concept_lesson_id == concept_lesson_id,
                LearningActivity.source_assignment_code == assignment_code,
            )
            .first()
        )
        if existing:
            top_up_activity(db, existing, group_questions)
            continue

        concept_lesson = group_questions[0].concept_lesson
        if concept_lesson_id:
            title = activity_title(concept_lesson.title, activity_type, assignment_code)
            sequence = concept_lesson.sequence
        else:
            day_set = day_set_parts(assignment_code)
            if day_set:
                day, form = day_set
                title = f"{chapter.title} — {_DAY_SETS[day][1]} {form}"
                sequence = 9000 + day * 10 + ord(form) - ord("A")  # day by day, form by form
            else:
                title = activity_title(chapter.title, activity_type, assignment_code)
                sequence = 9999  # chapter-scoped capstones sort after every skill's own activities

        activity = LearningActivity(
            chapter_id=chapter.id,
            concept_lesson_id=concept_lesson_id,
            activity_type=activity_type,
            title=title,
            sequence=sequence,
            pacing_day=(day_set_parts(assignment_code) or (None,))[0] or DEFAULT_PACING_DAY.get(activity_type),
            evaluation_mode=evaluation_mode_for(group_questions),
            estimated_minutes=max(len(group_questions) * 2, 5),
            status="DRAFT",
            source_assignment_code=assignment_code,
            created_by=created_by_user_id,
        )
        db.add(activity)
        db.flush()
        for i, question in enumerate(sorted(group_questions, key=lambda q: q.code), start=1):
            db.add(LearningActivityQuestion(learning_activity_id=activity.id, question_id=question.id, sequence=i))
        created.append(activity)

    db.commit()
    for activity in created:
        db.refresh(activity)
    return created


# --- Assignment creation -----------------------------------------------


# A-030 (30 Nov 2026): the fields an assignment is created with were stored
# exactly as sent. Proven: 0 attempts told a child who had never started
# "You've used all your attempts"; a pacing mode over 20 characters was an
# unhandled database error (a 500) on Postgres; a due date that is not a date
# is silently ignored by term marks and the weekly report. These are checked
# here so every caller is held to them -- the Assign screen, self-practice
# (3 attempts) and Foundation Repair (the default 3). Whether a due date has
# already passed is checked at the route instead: the weekly-report tests set
# past dates through this function on purpose.
ASSIGNMENT_MIN_ATTEMPTS, ASSIGNMENT_MAX_ATTEMPTS = 1, 5  # what the Assign screen offers
PACING_MODES = ("FIVE_DAY", "EXTENDED")
_PLAIN_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _checked_assignment_fields(
    *, pacing_mode: str, due_date: str | None, available_from: str | None, max_attempts: int,
) -> tuple[str | None, None]:
    """The checked (due_date, available_from) -- or a written refusal."""
    from datetime import date
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or not (
        ASSIGNMENT_MIN_ATTEMPTS <= max_attempts <= ASSIGNMENT_MAX_ATTEMPTS
    ):
        api_error(
            422, "VALIDATION_ERROR",
            f"Choose between {ASSIGNMENT_MIN_ATTEMPTS} and {ASSIGNMENT_MAX_ATTEMPTS} attempts for this practice.",
        )
    if pacing_mode not in PACING_MODES:
        api_error(422, "VALIDATION_ERROR", "Choose the five-day plan or the extended plan for this practice.")
    due = (due_date or "").strip() or None
    if due is not None:
        try:
            if not _PLAIN_DATE.match(due):
                raise ValueError(due)
            date.fromisoformat(due)
        except ValueError:
            api_error(422, "VALIDATION_ERROR", "That due date isn't a real date. Choose one from the calendar.")
    # Stored and never read since the field was added; no screen sends it. The
    # five-day automatic release it is meant for is still to come, so a value
    # here would be a promise nothing keeps. Refused until that is built.
    if (available_from or "").strip():
        api_error(
            422, "VALIDATION_ERROR",
            "A start date for practice isn't available yet. Leave it out and the practice can be started straight away.",
        )
    return due, None


def create_assignment(
    db: Session,
    *,
    school: School,
    learning_activity: LearningActivity,
    assigned_by_user_id: str,
    class_name: str | None = None,
    section: str | None = None,
    student_ids: list[str] | None = None,
    reason: str = "SCHEDULED",
    source_prerequisite_link_id: str | None = None,
    pacing_mode: str = "FIVE_DAY",
    due_date: str | None = None,
    available_from: str | None = None,
    max_attempts: int = 3,
    section_scope: tuple[str, str, str] | None = None,
) -> Assignment:
    due_date, available_from = _checked_assignment_fields(
        pacing_mode=pacing_mode, due_date=due_date, available_from=available_from, max_attempts=max_attempts,
    )
    if learning_activity.status != "PUBLISHED":
        api_error(422, "VALIDATION_ERROR", "Only a published activity can be assigned.")
    if not class_name and not student_ids:
        api_error(422, "VALIDATION_ERROR", "Choose a class to assign to.")

    targets_query = db.query(Student).filter(Student.school_id == school.id, Student.is_active.is_(True))
    if student_ids:
        students = targets_query.filter(Student.id.in_(student_ids)).all()
        found_ids = {s.id for s in students}
        missing = set(student_ids) - found_ids
        if missing:
            # The ids used to be listed in the sentence itself. They are
            # for a program, not a person, so they travel in `details`.
            api_error(
                404,
                "NOT_FOUND",
                "Some of those students couldn't be found in this school.",
                {"missingStudentIds": sorted(missing)},
            )
    else:
        # `section` (30 Sep 2026) narrows a class-wide assignment to one
        # section. Students store class and section as two separate fields
        # (routes_roster.py: class_name="5", section="A"), so a class_name
        # alone can only ever mean "every section of Class 5" -- there was
        # no way for a teacher to target 5A on its own, and typing "5A"
        # (the old form's own hint) matched nobody. Omitting it (None) keeps
        # the original whole-class behaviour exactly, for every existing
        # caller. Blank/whitespace is treated the same as omitted, and a real
        # value is stripped the same way teacher_assignment_service stores
        # TeacherSectionAssignment.section, which is where the teacher UI
        # reads the value from. Ignored when student_ids is given, like
        # class_name itself.
        section = (section or "").strip() or None
        class_query = targets_query.filter(Student.class_name == class_name)
        if section is not None:
            class_query = class_query.filter(Student.section == section)
        students = class_query.all()
        if not students:
            where = f"Class {class_name}, Section {section}" if section is not None else f"Class {class_name}"
            api_error(422, "VALIDATION_ERROR", f"There are no active students in {where}.")

    # The same set is not set twice for the same section while the first is
    # still open (#244: a double-click on Assign gave Class 7A two copies).
    # A Re-Attempt or Missed Practice is meant to repeat a set, and a
    # chosen-students assignment is a different audience, so neither is held.
    if not student_ids and reason in ("SCHEDULED", "TEACHER_SELECTED"):
        already = (
            db.query(Assignment.id)
            .filter(
                Assignment.school_id == school.id,
                Assignment.learning_activity_id == learning_activity.id,
                Assignment.class_name == class_name,
                Assignment.section == section,
                Assignment.status == "ACTIVE",
            )
            .first()
        )
        if already:
            api_error(
                409,
                "ALREADY_ASSIGNED",
                "This practice is already set for that section and is still open. Find it in the Practice Tracker.",
            )

    # Section scope (1 Oct 2026, Practice Tracker): record which
    # (class_level, section, board_course) this assignment was set for, so
    # read access and the tracker's section filters can be answered from
    # the row itself -- see the Assignment model's comment. Purely
    # descriptive: nothing above (who gets targeted) depends on it. Only a
    # class-wide assignment gets a class level/section; a student_ids
    # assignment is not section-scoped (section stays None, matching the
    # targeting rule above, which ignores section in that case too).
    #
    # `section_scope` (13 Oct 2026) is the exception: a caller that has
    # already verified which (class_level_id, section, board_course_id) a
    # student_ids assignment belongs to passes it, and it is recorded as is.
    # Only Foundation Repair does this today (foundation_repair_service.
    # approve_recommendation); who is targeted is unchanged by it.
    class_level = None
    if class_name and not student_ids:
        class_level = db.query(ClassLevel).filter(ClassLevel.code == class_name).first()
    chapter = db.get(Chapter, learning_activity.chapter_id)
    if section_scope is not None:
        scope_class_level_id, scope_section, scope_board_course_id = section_scope
    else:
        scope_class_level_id = class_level.id if class_level else None
        scope_section = None if student_ids else section
        scope_board_course_id = chapter.board_course_id if chapter else None

    assignment = Assignment(
        school_id=school.id,
        learning_activity_id=learning_activity.id,
        assigned_by_user_id=assigned_by_user_id,
        class_name=class_name,
        section=scope_section,
        class_level_id=scope_class_level_id,
        board_course_id=scope_board_course_id,
        reason=reason,
        source_prerequisite_link_id=source_prerequisite_link_id,
        pacing_mode=pacing_mode,
        due_date=due_date,
        available_from=available_from,
        max_attempts=max_attempts,
    )
    db.add(assignment)
    db.flush()
    for student in students:
        db.add(AssignmentTarget(assignment_id=assignment.id, student_id=student.id))
    db.commit()
    db.refresh(assignment)
    return assignment


# --- Attempt lifecycle ---------------------------------------------------


def _get_owned_target(db: Session, student: Student, assignment_target_id: str) -> AssignmentTarget:
    target = db.get(AssignmentTarget, assignment_target_id)
    if not target or target.student_id != student.id:
        api_error(404, "NOT_FOUND", "That practice couldn't be found. It may have been removed by your teacher.")
    return target


def start_attempt(db: Session, student: Student, assignment_target_id: str) -> Attempt:
    target = _get_owned_target(db, student, assignment_target_id)
    assignment = target.assignment
    if assignment.status != "ACTIVE":
        api_error(422, "ASSIGNMENT_CLOSED", "This practice has been closed, so it can't be started.")
    # A-011 (#251, part 1): hide the question, not the set -- unless hiding
    # it leaves too few questions to be worth setting, in which case the set
    # is held until the question comes back. Only on starting: a child who
    # already has it open finishes rather than losing their work.
    if set_is_held(db, assignment.learning_activity_id):
        api_error(
            422,
            "SET_ON_HOLD",
            "Your teacher is checking a question in this practice, so it's paused for now. "
            "It will be back once they're done.",
        )

    # R4-1 (Phase 4 re-audit, 10 Dec 2026): hold this child's practice row
    # while deciding. Without it, a second request (a reload while the page
    # is still opening) could commit its attempt between the two reads
    # below, so this one saw "none open" and then "one attempt, still open"
    # and told the child to submit an attempt they never saw -- or, on a
    # one-attempt set, that every attempt was used. With it, the second
    # request waits here, then finds the first one's attempt and resumes it.
    # SQLite ignores row locks; the unique-constraint handler below still
    # covers it there. Lock order is the practice row, then an attempt
    # insert; submit_attempt locks an attempt, then writes this row, and
    # never the other way round, so the two cannot deadlock. The row is
    # read afresh (populate_existing): a teacher may have just granted an
    # extra attempt. Flush first, so a change this session made to the row
    # and has not written yet is written inside this transaction and read
    # back, not thrown away by the fresh read (a request starts with none;
    # a caller that grants and starts in one session would lose its grant).
    db.flush()
    target = (
        db.query(AssignmentTarget)
        .filter(AssignmentTarget.id == target.id)
        .with_for_update()
        .populate_existing()
        .first()
    )
    if target is None:
        # Taken off the child's list by a section move while this request
        # waited for it (person_edit_service, P4-D5).
        api_error(404, "NOT_FOUND", "This practice is no longer on your list.")

    # Resume an already-open attempt rather than starting a duplicate --
    # this is what makes a page-refresh mid-attempt safe, and half of
    # blueprint 8.1's idempotent-submit requirement (the other half is
    # submit_attempt's own re-submit guard below).
    in_progress = (
        db.query(Attempt)
        .filter(Attempt.assignment_target_id == target.id, Attempt.status == "IN_PROGRESS")
        .order_by(Attempt.attempt_number.desc())
        .first()
    )
    if in_progress:
        return in_progress

    attempt_count = db.query(func.count(Attempt.id)).filter(Attempt.assignment_target_id == target.id).scalar() or 0
    # target.bonus_attempts (20 Aug 2026, teacher reattempt-approval surface)
    # is this one student's own extra allowance on top of the assignment's
    # shared max_attempts -- see grant_extra_attempt below.
    if attempt_count >= assignment.max_attempts + target.bonus_attempts:
        api_error(422, "ATTEMPT_LIMIT_REACHED", "You've used all your attempts for this practice. Ask your teacher if you need another one.")
    if attempt_count > 0:
        latest = (
            db.query(Attempt)
            .filter(Attempt.assignment_target_id == target.id)
            .order_by(Attempt.attempt_number.desc())
            .first()
        )
        if latest.status not in ("SUBMITTED", "EVALUATED"):
            api_error(409, "ATTEMPT_IN_PROGRESS", "Submit your current attempt before starting a new one.")

    attempt = Attempt(assignment_target_id=target.id, attempt_number=attempt_count + 1, status="IN_PROGRESS")
    db.add(attempt)
    target.status = "IN_PROGRESS"
    try:
        db.commit()
    except (IntegrityError, StaleDataError):
        # StaleDataError: the practice row itself was gone when its status
        # was written -- taken off a child moved to another section at this
        # moment (P4-D5); answered below.
        #
        # A-016: two tabs, or a double tap on Start on a slow phone. Both
        # requests counted the attempts, both picked the same number, and the
        # unique constraint on (assignment_target_id, attempt_number) let only
        # one in. No mark was ever at risk -- the database saw to that -- but
        # the loser used to get "Something went wrong" on a child's screen for
        # pressing a button twice, and its error text carried the row's values
        # into the logs (A-038).
        #
        # The other request has made exactly the attempt this one was asking
        # for, so hand that back. Re-raise if it is somehow not there, rather
        # than swallowing an integrity error that means something else.
        target_id = assignment_target_id  # not target.id: after a failed write the session can't reload it
        db.rollback()
        raced = (
            db.query(Attempt)
            .filter(Attempt.assignment_target_id == target_id, Attempt.status == "IN_PROGRESS")
            .order_by(Attempt.attempt_number.desc())
            .first()
        )
        if raced is None:
            # The child was moved to another section by their school at this
            # very moment, and this practice came off their list with it
            # (person_edit_service, P4-D5): say so, not "Something went wrong".
            if db.get(AssignmentTarget, target_id) is None:
                api_error(404, "NOT_FOUND", "This practice is no longer on your list.")
            raise
        return raced
    db.refresh(attempt)
    return attempt


# --- Teacher/Admin: reattempt approval (20 Aug 2026) -----------------------


def grant_extra_attempt(db: Session, target: AssignmentTarget) -> AssignmentTarget:
    """One more attempt for this one student on this one assignment,
    approved by their teacher (or an admin) -- see start_attempt's own
    ATTEMPT_LIMIT_REACHED message, which has said "ask your teacher" since
    Phase 3 kicked off. Increments AssignmentTarget.bonus_attempts, which is
    per-target, not per-Assignment, so it never changes the limit for any
    other student sharing the same Assignment row. Authorization (does this
    caller own/have scope over the assignment) is the route layer's job,
    same as every other teacher-facing endpoint in this module -- this
    function trusts its caller already checked.

    Deliberately does NOT commit -- audit_service.py's own convention is
    that a sensitive action's audit-log row is added right next to (and
    committed atomically with) the action it records, so the route handler
    logs the audit event and commits both together in one transaction."""
    target.bonus_attempts += 1
    return target


def _get_owned_attempt(db: Session, student: Student, attempt_id: str) -> Attempt:
    attempt = db.get(Attempt, attempt_id)
    if not attempt or attempt.assignment_target.student_id != student.id:
        api_error(404, "NOT_FOUND", "That attempt couldn't be found.")
    return attempt


def _activity_question_ids(db: Session, learning_activity_id: str) -> set[str]:
    """Every question in the set, withdrawn ones included. For callers that
    ask "is this question part of this set at all"."""
    rows = db.query(LearningActivityQuestion.question_id).filter(LearningActivityQuestion.learning_activity_id == learning_activity_id).all()
    return {r[0] for r in rows}


def withdrawn_question_ids(db: Session, learning_activity_id: str) -> set[str]:
    """The questions in this set that a person has sent back for rework, so
    they are no longer served or marked (A-011)."""
    rows = (
        db.query(LearningActivityQuestion.question_id)
        .join(Question, Question.id == LearningActivityQuestion.question_id)
        .filter(
            LearningActivityQuestion.learning_activity_id == learning_activity_id,
            withdrawn_question_clause(),
        )
        .all()
    )
    return {r[0] for r in rows}


def servable_questions(db: Session, learning_activity_id: str) -> list[Question]:
    """The questions a child is given, in order, with withdrawn ones left
    out (A-011). The one place that decides what a set currently contains --
    the attempt payload, saving an answer and marking all read it, so they
    cannot disagree about which questions the set has."""
    return (
        db.query(Question)
        .join(LearningActivityQuestion, LearningActivityQuestion.question_id == Question.id)
        .filter(
            LearningActivityQuestion.learning_activity_id == learning_activity_id,
            ~withdrawn_question_clause(),
        )
        .order_by(LearningActivityQuestion.sequence)
        .all()
    )


def set_is_held(db: Session, learning_activity_id: str) -> bool:
    """Whether a set has been held because withdrawing a question left it
    under the minimum (#251, part 1).

    A set that was always small is NOT held: the demo school's Case Study is
    five questions by design, and holding it would be this fix breaking
    something nobody asked it to touch. Only a set that lost a question and
    then fell short is held."""
    if not withdrawn_question_ids(db, learning_activity_id):
        return False
    remaining = (
        db.query(func.count(LearningActivityQuestion.id))
        .join(Question, Question.id == LearningActivityQuestion.question_id)
        .filter(
            LearningActivityQuestion.learning_activity_id == learning_activity_id,
            ~withdrawn_question_clause(),
        )
        .scalar()
        or 0
    )
    return remaining < MIN_SET_SIZE


# --- The child's working (#163, 22 Oct 2026) ----------------------------------

# Long enough for a Class 10 calculation set out step by step; short enough
# that a pasted essay can't be stored against a maths answer.
WORKING_MAX_CHARS = 2000

# The longest answer, in practice and on a mock paper (NEW-B2C-34, 26 Dec 2026).
# Marking time grows with the square of the length: 2,000 letters take under
# a tenth of a second, 16,000 took five to eleven. The screen's boxes stop at
# the same number (ANSWER_MAX, frontend/lib/studentPractice.ts).
ANSWER_MAX_CHARS = 2000


def accepts_working(question: Question) -> bool:
    """True when the child may type their working under the answer: a
    Numeric Entry question worth 2 or more marks that is marked
    automatically. Only these have a calculation behind the final answer
    for a teacher to give method marks for (Ashalatha's clarification,
    item 5: "For a longer answer, the teacher should still give marks for
    correct working"). One-mark questions get no box: a one-mark answer is
    right or wrong."""
    return (
        bool(question.auto_gradable)
        and (question.question_type or "").strip() == "Numeric Entry"
        and (question.marks or 0) >= 2
    )


def _clean_working(text: str | None) -> str | None:
    if text is None:
        return None
    text = text.replace("\r\n", "\n").strip()
    if not text:
        return None
    if len(text) > WORKING_MAX_CHARS:
        api_error(422, "VALIDATION_ERROR", f"Your working can be up to {WORKING_MAX_CHARS} characters.")
    return text


def save_answer(
    db: Session,
    student: Student,
    attempt_id: str,
    question_id: str,
    response_text: str | None,
    working_text: str | None = None,
    *,
    working_sent: bool = False,
) -> AttemptAnswer:
    """Saves the child's answer and, for a question that accepts_working,
    their working. working_sent says whether the request carried a working
    field at all: an answer saved without one (the answer box on its own)
    leaves any working already saved alone, so the two boxes can be saved
    independently. Working sent for a question that takes none is
    ignored."""
    attempt = _get_owned_attempt(db, student, attempt_id)
    if attempt.status != "IN_PROGRESS":
        api_error(409, "ATTEMPT_LOCKED", "This attempt has already been submitted and can no longer be changed.")
    if response_text is not None and len(response_text) > ANSWER_MAX_CHARS:
        api_error(422, "VALIDATION_ERROR", f"An answer can be up to {ANSWER_MAX_CHARS} characters.")

    activity = attempt.assignment_target.assignment.learning_activity
    if question_id not in _activity_question_ids(db, activity.id):
        api_error(422, "VALIDATION_ERROR", "That question isn't part of this practice.")
    if question_id in withdrawn_question_ids(db, activity.id):
        # A-011: withdrawn while the child had the set open. Their screen
        # still shows it, so this is the first they hear of it -- and it is
        # not their mistake, so it does not read like one. It will not be
        # marked either way (submit_attempt leaves it out of the total).
        api_error(
            409,
            "QUESTION_WITHDRAWN",
            "Your teacher has taken this question out of the practice, so your answer to it won't be marked. "
            "Everything else you have written is saved.",
        )

    question = db.get(Question, question_id)
    answer = (
        db.query(AttemptAnswer)
        .filter(AttemptAnswer.attempt_id == attempt.id, AttemptAnswer.question_id == question_id)
        .first()
    )
    now = datetime.now(UTC)
    store_working = working_sent and accepts_working(question)
    working = _clean_working(working_text) if store_working else None
    if answer:
        answer.response_text = response_text
        answer.answered_at = now
        if store_working:
            answer.working_text = working
    else:
        answer = AttemptAnswer(
            attempt_id=attempt.id,
            question_id=question_id,
            response_text=response_text,
            working_text=working,
            max_score=question.marks,
            answered_at=now,
        )
        db.add(answer)
    try:
        db.commit()
    except IntegrityError:
        # A-016: two saves of the same question at once -- the answer box and
        # the working box, or a retried request. Both found no row and both
        # inserted; (attempt_id, question_id) is unique, so one lost.
        #
        # The row the winner made is NOT this request's answer, so handing it
        # back would drop what the child just typed while the screen said
        # saved. Take their row and put this request's answer into it, which
        # is what a single save would have done.
        db.rollback()
        answer = (
            db.query(AttemptAnswer)
            .filter(AttemptAnswer.attempt_id == attempt.id, AttemptAnswer.question_id == question_id)
            .first()
        )
        if answer is None:
            raise
        answer.response_text = response_text
        answer.answered_at = now
        if store_working:
            answer.working_text = working
        db.commit()
    db.refresh(answer)
    return answer


# --- Auto-marking ---------------------------------------------------------


# What a typed answer is reduced to before two answers are compared (#244, 19
# Nov 2026). Only spelling of the SAME answer is made equal: case, spaces
# around an operator, which sign means "times", how a power or a minus is
# written, a full stop at the end. A different answer is never made equal.
_SUPERSCRIPT_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻", "0123456789-")
_SUPERSCRIPT_RUN = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁻]+")
_DASHES = str.maketrans({"−": "-", "–": "-", "—": "-", "‒": "-", "﹣": "-", "－": "-"})
_THOUSANDS = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{2,3})+)(?![\d,])")
_BRACED_EXPONENT = re.compile(r"\^\s*[({]\s*([^)}]+?)\s*[)}]")
_TIMES_SIGN = re.compile(r"\s*[×*·∙⋅]\s*")
_TIMES_LETTER_X = re.compile(r"(?<=[\d)])\s*x\s*(?=[\d(])")
# A colon joins the two halves of a ratio or a clock time, so the spaces
# around it mean nothing: "3 : 4" is "3:4" and "9 : 45" is "9:45" (A-006).
_OPERATOR_SPACES = re.compile(r"\s*([+\-×÷/^=<>():])\s*")
_LEADING_VARIABLE = re.compile(r"^[a-z]\s*=\s*")
# "p.m.", "pm", "P M" after a digit are one thing. Anchored to a digit so
# the ordinary word "am" is left alone ("i am 9" keeps its "am"), and
# spelled out to a single space so "1:15pm" and "1:15 p.m." meet (A-006).
_MERIDIEM = re.compile(r"(?<=\d)\s*([ap])\s*\.?\s*m\s*\.?(?![a-z])")
_COMMA_THEN_SPACE = re.compile(r",\s+")


def _list_parts(text: str) -> list[str] | None:
    """The parts of a comma-separated list, or None when the text is a
    single number that happens to carry grouping commas (A-003).

    The signal is the key's own punctuation. A comma followed by a space is
    a list ("5, 100", "1,000, 2,000") -- nobody writes one number that way.
    Without the space it is a list only when the commas cannot be grouping
    commas ("97,44,61"), because "120,240,360" and "19,250" are written
    the same way and only the content can say which is meant; those stay
    numbers, as they were before this change.
    """
    if _COMMA_THEN_SPACE.search(text):
        return _COMMA_THEN_SPACE.split(text.strip())
    if "," in text and not units.is_grouped_number(text):
        return text.strip().split(",")
    return None


def _list_values(text: str, count: int) -> list[str] | None:
    """A written list read as exactly `count` values, or None when it does
    not come apart into that many. The key says how many numbers to expect,
    so the one child's answer "1,000 2,000" is two thousands where the key
    is a list of two and would be a single number where it is not (A-003).
    The splits are tried in order: a comma then a space, then every comma,
    then whitespace; the first that gives the expected count wins."""
    for parts in (_COMMA_THEN_SPACE.split(text), text.split(","), text.split()):
        if len(parts) == count:
            values = [_normalize_value(part, as_list=False) for part in parts]
            if all(values):
                return values
    return None


def _normalize_value(text: str, *, as_list: bool | None = None) -> str:
    """One written value reduced for comparison. `as_list` says whether to
    read the commas as separators; None works it out from this text alone,
    and a caller comparing two answers passes the KEY's answer for both, so
    that a child's "5,100" is read as the list the key asks for rather than
    as the number it would look like on its own (A-003).
    """
    value = text.lower().translate(_DASHES)
    value = _SUPERSCRIPT_RUN.sub(lambda m: "^" + m.group(0).translate(_SUPERSCRIPT_DIGITS), value)
    value = value.replace("**", "^")
    value = _BRACED_EXPONENT.sub(r"^\1", value)
    value = _MERIDIEM.sub(r" \1m", value)
    if as_list is None:
        as_list = _list_parts(value) is not None
    if as_list and _COMMA_THEN_SPACE.search(value):
        # Each part is a value in its own right, so "1,000, 2,000" keeps its
        # thousands and still separates into two. Only a comma followed by a
        # space parts the list here; a comma with no space after it is left
        # to the ordinary path below, which already turns every comma that
        # cannot be a grouping comma into a space ("1,2,3" -> "1 2 3"), and
        # to _list_values, which knows how many parts to expect.
        parts = [_normalize_value(part, as_list=False) for part in _COMMA_THEN_SPACE.split(value)]
        # The parts are rejoined and run through the operator spacing once
        # more, so that a list reads exactly as the same answer written
        # without the commas: "Panda (1,1), Lion (2,5)" and
        # "Panda (1,1) Lion (2,5)" are one answer, as they were before this
        # change, because a bracket closes up against what follows it.
        return _OPERATOR_SPACES.sub(r"\1", " ".join(p for p in parts if p)).strip()
    # "19,250" and "1,00,000" are one number; any other comma separates.
    value = _THOUSANDS.sub(lambda m: m.group(1).replace(",", ""), value)
    value = value.replace(",", " ")
    value = _TIMES_SIGN.sub("×", value)
    value = _TIMES_LETTER_X.sub("×", value)
    value = _OPERATOR_SPACES.sub(r"\1", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value.rstrip(". ").strip()


def _drop_variable(value: str) -> str:
    """"x=3" -> "3": the child may leave out the name of the unknown."""
    return _LEADING_VARIABLE.sub("", value)


def _variable_name(value: str) -> str | None:
    """The unknown a value names, or None when it names none: "x=3" -> "x"."""
    match = _LEADING_VARIABLE.match(value)
    return match.group(0)[0] if match else None


def _names_a_different_unknown(given: str, expected: str) -> bool:
    """True when both answers name an unknown and the names differ, so
    dropping the name would make "y = 3" right for the key "x = 3" (A-005).
    Where only one side names one, the name is still dropped: the key "3"
    written "x = 3" is the same answer, and a child who shows the unknown
    is not marked down for it (#244)."""
    given_name, expected_name = _variable_name(given), _variable_name(expected)
    return bool(given_name) and bool(expected_name) and given_name != expected_name


def _value_without_labels(normalized: str) -> str | None:
    """The key part "base 2" or "2 reflection lines" as just its value ("2"),
    for a child who types only the value into a box. None unless the part
    has a number in it and words around it: "eight thousand forty-five"
    has no digit, so it is never cut down to one of its words."""
    tokens = normalized.split(" ")
    if len(tokens) < 2:
        return None
    kept = [t for t in tokens if re.search(r"[\d^×/=()+]", t)]
    if not kept or len(kept) == len(tokens) or not any(re.search(r"\d", t) for t in kept):
        return None
    # Only plain words are label words; "p.m.", "a.m." or "1:15pm" style
    # tails belong to the answer and must stay (a bare 1:15 is not 1:15 p.m.).
    dropped = [t for t in tokens if t not in kept]
    if not all(re.fullmatch(r"[a-z]{3,}", t) for t in dropped):
        return None
    return " ".join(kept)


# Currency/unit noise _numeric_value strips before parsing a blank as a
# number. Deliberately a small, curated vocabulary -- NOT a general "eat any
# trailing word" pattern -- so a wrong free-text answer that merely happens
# to contain the right number (e.g. "subtract 500 each time" when the
# correct answer is "add 500 each time") can never numeric-match: after
# stripping, anything other than a bare currency-prefixed/unit-suffixed
# number still fails float() and falls back to plain string comparison.
_LEADING_CURRENCY_RE = re.compile(r"^(rs\.?|inr|usd)\s*|^[₹$]\s*", re.IGNORECASE)
# Units of time a school answer is written in that are not measured units:
# a month is not a fixed number of days, so units.py carries no month, but
# "6 months" still has to read as the number 6.
_UNMEASURED_UNITS = ("weeks", "week", "months", "month")
# Built from units.spellings(), longest first, rather than written out a
# second time here: the hand-written list this replaces knew "kg" but not
# "kgs", "litres" but not "ltr", and no unit added after it was written
# (inch, celsius, cm3, m/s) -- so a child writing one of those had a
# correct number read as free text (A-006). Still a closed vocabulary, so
# free text that merely ends in a word ("add 500 each time") is untouched.
_TRAILING_UNIT_RE = re.compile(
    r"\s*(" + "|".join(re.escape(s) for s in units.spellings() + _UNMEASURED_UNITS) + r")\.?$",
    re.IGNORECASE,
)


def _numeric_value(text: str) -> float | None:
    """Best-effort extraction of the number a free-text numeric answer
    represents, so formatting that doesn't change the underlying value --
    thousands-separator commas, a leading currency symbol, a trailing unit
    label, a leading '+', or trailing zeros/decimal precision -- never
    causes a mathematically correct answer to be marked wrong (found via the
    20 Aug 2026 pilot scan: "19,250 km" was marked incorrect against a
    correct_answer of "19250"). Returns None when the text isn't -- once
    that noise is stripped -- a single clean number, so callers fall back to
    exact string comparison for genuine free text; this only ever makes
    grading MORE lenient toward equivalent values, never lenient toward
    wrong ones.
    """
    cleaned = re.sub(r"\s+", " ", text.translate(_DASHES).replace(",", "")).strip()
    cleaned = re.sub(r"^([-+])\s+(?=\d)", r"\1", cleaned)
    cleaned = _LEADING_CURRENCY_RE.sub("", cleaned)
    cleaned = _TRAILING_UNIT_RE.sub("", cleaned).strip()
    cleaned = cleaned.lstrip("+")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


# A Required unit with none recorded: the unit cannot be checked, so any is
# taken, as before.
ANY_UNIT = "*"


def _written_unit(text: str) -> str | None:
    """The currency or unit written with a number ("₹480" -> "rupee", "16 cm"
    -> "cm"), as a units code where there is one, else the word itself;
    None for a bare number."""
    cleaned = re.sub(r"\s+", " ", text.replace(",", "")).strip()
    if _LEADING_CURRENCY_RE.match(cleaned):
        return "rupee"
    match = _TRAILING_UNIT_RE.search(cleaned)
    if not match:
        return None
    word = match.group(1).lower().rstrip(".")
    # A speed is its own unit, not its first half. Until 23 Nov 2026 "km/h"
    # was folded to "km" here so that "60 km/h" could match an answer
    # recorded in km; what it also did was make "60 km/h" right for a key of
    # 60 kilometres, a different quantity (A-028). units_named_in now reads
    # the compound unit out of the question's own wording instead, so a
    # speed question still accepts the speed.
    return units.unit_code(word) or word


# A single letter is only a unit where it is one of these: "p" is a page or
# a part far more often than a paisa, and the rest are not units at all.
# (The list the word-by-word scan this replaces allowed.)
_SINGLE_LETTER_UNITS = ("g", "m", "l", "h", "s")
def _unit_pattern(spellings: tuple[str, ...], *, after_a_digit: bool) -> re.Pattern:
    """One pattern matching any of these spellings where it stands as a unit
    and not as part of a word. They arrive longest first, so "km/h" is read
    as a speed and not as a kilometre, and "square centimetres" as an area
    and not as a centimetre (A-028: the word-by-word scan this replaces
    split the wording on letters alone, so a compound unit was invisible to
    it and "60 km/h" in a question read as kilometres)."""
    body = "|".join(re.escape(s) for s in spellings)
    # A unit may not begin in the middle of a word, so "min" inside "mind"
    # and "m" inside "metal" are not units. A spelling that starts with a
    # letter may not follow a digit either: "6s" in "the two 6s in 66,205"
    # is not six seconds, and reading it as one used to accept "54000
    # seconds" for a place-value question. A symbol may: "10%" and "45°"
    # are written with nothing between.
    before = r"(?<![A-Za-z])" if after_a_digit else r"(?<![A-Za-z0-9])"
    return re.compile(before + "(" + body + r")(?![A-Za-z0-9])", re.IGNORECASE)


_UNIT_WORDS_RE = _unit_pattern(
    tuple(s for s in units.spellings() if s[:1].isalpha() and (len(s) > 1 or s in _SINGLE_LETTER_UNITS)),
    after_a_digit=False,
)
_UNIT_SYMBOLS_RE = _unit_pattern(
    tuple(s for s in units.spellings() if not s[:1].isalpha()),
    after_a_digit=True,
)
# Units written inside a longer unit: "cm" within "16 cm²". A question that
# gives an area in cm² asks for a side in cm, and nothing else in the
# wording says so, so the parts of a compound unit count as named too
# (what the word-by-word scan before 23 Nov 2026 did by accident, and the
# only thing it got right that this does not do on purpose). Two letters at
# least: a single letter stuck to a digit is the "6s" case above.
_UNIT_FRAGMENT_RE = re.compile(r"[A-Za-z]{2,}")


def units_named_in(stem: str | None) -> frozenset:
    """The units a question's own wording names ("A bus travels 450 km" ->
    {"km"}; "at 60 km/h for 2 hours" -> {"kmh", "km", "h"}), so a child who
    writes the question's unit is never marked down where no answer unit is
    recorded."""
    text = stem or ""
    written = _UNIT_WORDS_RE.findall(text) + _UNIT_SYMBOLS_RE.findall(text) + _UNIT_FRAGMENT_RE.findall(text)
    found = {code for code in (units.unit_code(w) for w in written) if code}
    if "₹" in text:
        found.add("rupee")
    # A question that names a distance and a time names the speed as well,
    # even where it never writes "km/h" itself (A-028).
    return frozenset(found | units.rates_from(found))


def _same_text(response_blank: str, candidate_blank: str, *, allow_label_drop: bool = False) -> bool:
    """The same written answer, whatever its case, spacing or sign spelling;
    also "x=3" for "3" (and the other way) and, where the answer is written
    in several boxes, just the value for a labelled part ("2" for "Base 2").
    The label is only ever dropped from the KEY: a response with a label of
    its own ("decrease 11" for "Increase 11") must still match whole.

    `allow_label_drop` is the count of boxes, from _blanks_match: true only
    where the answer has more than one part. A one-box answer keeps its
    label, because nothing on screen tells the child what the label was and
    dropping it accepts the wrong answer -- "11" for "Decrease 11", "3" for
    "quarter past 3" (A-004). Where there are several boxes, each carries
    its label (answer_blank_labels), so the child has been shown which part
    goes in which box and types the value alone.
    """
    key_parts = _list_parts(candidate_blank)
    as_list = key_parts is not None
    given = _normalize_value(response_blank, as_list=as_list)
    expected = _normalize_value(candidate_blank, as_list=as_list)
    if given == expected:
        return True
    if key_parts is not None:
        expected_values = [_normalize_value(part, as_list=False) for part in key_parts]
        if _list_values(response_blank, len(expected_values)) == expected_values:
            return True
    if not _names_a_different_unknown(given, expected) and _drop_variable(given) == _drop_variable(expected):
        return True
    if not allow_label_drop:
        return False
    bare = _value_without_labels(expected)
    if bare is None:
        return False
    if given == bare:
        return True
    return not _names_a_different_unknown(given, bare) and _drop_variable(given) == _drop_variable(bare)


def _blank_matches(response_blank: str, candidate_blank: str, question_unit=None, *, allow_label_drop: bool = False) -> bool:
    if _same_text(response_blank, candidate_blank, allow_label_drop=allow_label_drop):
        return True
    response_value = _numeric_value(response_blank)
    candidate_value = _numeric_value(candidate_blank)
    if response_value is None or candidate_value is None or response_value != candidate_value:
        return False
    # Ashalatha, 10 Nov 2026 (rule 1): the number alone is right, and so is
    # the number with the answer's own unit; the right number with another
    # unit, money or a word the answer does not use is wrong ("16 cm" for 16
    # steps, "₹480" for 480 children). Before, any trailing unit was ignored.
    # The unit the question itself asks for (recorded, or read from its
    # wording, as marking_rule does) also counts.
    written = _written_unit(response_blank)
    if written is None or question_unit == ANY_UNIT or written == _written_unit(candidate_blank):
        return True
    allowed = question_unit if isinstance(question_unit, frozenset) else frozenset({question_unit} - {None})
    return written in allowed


def _blanks_match(response_blanks: list[str], candidate_blanks: list[str], question_unit: str | None = None) -> bool:
    # Several boxes: each one is labelled on screen, so a part's label may be
    # dropped from the key. One box: it may not (A-004, _same_text).
    allow_label_drop = len(candidate_blanks) > 1
    return len(response_blanks) == len(candidate_blanks) and all(
        _blank_matches(r, c, question_unit, allow_label_drop=allow_label_drop)
        for r, c in zip(response_blanks, candidate_blanks)
    )


def _candidate_answers(question: Question) -> list[str]:
    candidates = [question.correct_answer or ""]
    if question.accepted_variants:
        candidates.extend(question.accepted_variants.split("|"))
    return [c for c in candidates if c and c.strip()]


# --- Measured answers: units, tolerance, rounding (Phase 4, #164) -----------
#
# Ashalatha's clarification note, item 5, as designed in
# PHASE4_UNITS_DESIGN.md (approved 13 Oct 2026). Applies to a Numeric Entry
# question with one blank, and only once its marking fields say so (see
# uses_measured_marking); every other question is marked by the code after
# this block exactly as before.

UNIT_RULES = ("NONE", "STATED", "REQUIRED")

# Grading notes recorded on AttemptAnswer.grading_note.
WRONG_UNIT = "WRONG_UNIT"
UNIT_MISSING = "UNIT_MISSING"
# A-043: a written answer the platform scored 0 because the child gave
# nothing at all. It is the only note that records why a 0 is a 0 rather
# than why a right number lost marks, and the result route keys the model
# answer on it, so it must mean exactly that and nothing else.
BLANK = "BLANK"
# A-011: the child answered, then the question was taken out of the set.
# Not right, not wrong, and out of the total -- so it must not sit in a
# teacher's marking queue either.
WITHDRAWN = "WITHDRAWN"


@dataclass(frozen=True)
class MarkingRule:
    unit_rule: str  # one of UNIT_RULES, after the Response Format default
    answer_unit: str | None  # a units.UNITS code
    allow_conversion: bool
    tolerance: Decimal | None
    decimal_places: int | None
    unit_mark: int
    # Where answer_unit came from: "RECORDED" (the question's own Answer
    # Unit), "QUESTION" (read from the question's wording, 13 Oct 2026,
    # app/services/unit_reader.py), or None when there is no unit.
    unit_source: str | None = None


@dataclass(frozen=True)
class GradeResult:
    is_correct: bool | None
    score: int | None
    note: str | None = None


def default_unit_rule(response_format: str | None) -> str:
    """The rule a question follows when none is recorded: STATED when its
    Response Format says the unit is stated in the question (1,270 Class 5
    questions), NONE otherwise."""
    return "STATED" if "unit stated" in (response_format or "").lower() else "NONE"


def parse_tolerance(text: str | None) -> Decimal | None:
    """A stored tolerance as a Decimal, or None when empty or unreadable.
    Writes are checked (routes_curriculum_admin, the importer), so an
    unreadable one can only be old or hand-made data; it is ignored rather
    than allowed to stop marking."""
    if text is None or not str(text).strip():
        return None
    try:
        value = Decimal(str(text).strip())
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0:
        return None
    return value


def marking_rule(question: Question) -> MarkingRule:
    rule = (question.unit_rule or "").strip().upper()
    if rule not in UNIT_RULES:
        rule = default_unit_rule(question.response_format)
    unit = units.unit_code(question.answer_unit) if question.answer_unit else None
    source = "RECORDED" if unit else None
    if unit is None and rule in ("STATED", "REQUIRED"):
        # Shailesh, 13 Oct 2026: the unit is read from the question when no
        # Answer Unit is recorded -- only where the question itself says it
        # ("in minutes", "how many metres"). A recorded unit always wins.
        unit = answer_unit_from_question(question.stem)
        source = "QUESTION" if unit else None
    unit_mark = question.unit_mark if question.unit_mark is not None and question.unit_mark >= 0 else 1
    places = question.decimal_places if question.decimal_places is not None and question.decimal_places >= 0 else None
    return MarkingRule(
        unit_rule=rule,
        answer_unit=unit,
        allow_conversion=bool(question.allow_unit_conversion),
        tolerance=parse_tolerance(question.numeric_tolerance),
        decimal_places=places,
        unit_mark=unit_mark,
        unit_source=source,
    )


# The six fields as people name them (workbook headers, the Curriculum
# Studio form) -> the Question attribute each is stored in.
MARKING_FIELD_LABELS = {
    "answer_unit": "Answer Unit",
    "unit_rule": "Unit Rule",
    "allow_unit_conversion": "Allow Conversion",
    "numeric_tolerance": "Tolerance",
    "decimal_places": "Decimal Places",
    "unit_mark": "Unit Mark",
}
MAX_DECIMAL_PLACES = 6


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


MAX_UNIT_MARK = 100
MAX_TOLERANCE_PLACES = 10


def _whole_number(value) -> int | None:
    """An int from 2, 2.0, "2" or " 2 "; None for anything else (2.5, "two",
    True, and anything with more than six digits, so "1e100000000" is never
    expanded)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if abs(value) < 10**6 else None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not number.is_finite() or number.adjusted() >= 6 or number != number.to_integral_value():
        return None
    return int(number)


def clean_marking_fields(raw: dict) -> tuple[dict, list[tuple[str, str]]]:
    """Checks the marking fields given (keys are Question attribute names,
    only those present are looked at) and returns (values to store,
    problems as (field, sentence) pairs). A blank value clears the field. Used by the workbook import
    and the Curriculum Studio edit, so both accept exactly the same things."""
    values: dict = {}
    problems: list[tuple[str, str]] = []
    for key, value in raw.items():
        label = MARKING_FIELD_LABELS[key]
        if key == "allow_unit_conversion":
            word = "" if _blank(value) or isinstance(value, bool) else str(value).strip().lower()
            # 1 and 0 too: a spreadsheet often holds them for Yes and No.
            if value is True or word in ("yes", "y", "true", "1", "1.0"):
                values[key] = True
            elif _blank(value) or value is False or word in ("no", "n", "false", "0", "0.0"):
                values[key] = False
            else:
                problems.append((key, f"{label} must be Yes or No."))
            continue
        if _blank(value):
            values[key] = None
            continue
        if key == "answer_unit":
            code = units.unit_code(str(value))
            if code is None:
                problems.append((key, f"{label} \"{str(value).strip()[:30]}\" is not one of the units marking knows."))
            else:
                values[key] = code
        elif key == "unit_rule":
            rule = str(value).strip().upper()
            if rule not in UNIT_RULES:
                problems.append((key, f"{label} must be None, Stated or Required."))
            else:
                values[key] = rule
        elif key == "numeric_tolerance":
            tolerance = parse_tolerance(str(value))
            if tolerance is None:
                problems.append((key, f"{label} must be a number of 0 or more."))
            elif -tolerance.normalize().as_tuple().exponent > MAX_TOLERANCE_PLACES:
                problems.append((key, f"{label} can have at most {MAX_TOLERANCE_PLACES} decimal places."))
            else:
                text = format(tolerance.normalize(), "f")
                if len(text) > 20:
                    problems.append((key, f"{label} must be less than 1,000,000."))
                else:
                    values[key] = text
        elif key == "decimal_places":
            places = _whole_number(value)
            if places is None or not 0 <= places <= MAX_DECIMAL_PLACES:
                problems.append((key, f"{label} must be a whole number from 0 to {MAX_DECIMAL_PLACES}."))
            else:
                values[key] = places
        elif key == "unit_mark":
            mark = _whole_number(value)
            if mark is None or not 0 <= mark <= MAX_UNIT_MARK:
                problems.append((key, f"{label} must be a whole number from 0 to {MAX_UNIT_MARK}."))
            else:
                values[key] = mark
    return values, problems


def marking_notes(question: Question) -> list[str]:
    """What a content reviewer should know about how this question is
    marked. Advice, never a quality flag: a flag would stop bulk approval,
    and a question with no unit recorded is still marked correctly (as
    before)."""
    if (question.question_type or "").strip() != "Numeric Entry":
        return []
    rule = marking_rule(question)
    notes = []
    if rule.unit_source == "QUESTION" and rule.unit_rule in ("STATED", "REQUIRED"):
        notes.append(
            f"Answer unit read from the question ({units.unit_label(rule.answer_unit)}). "
            "Record it to confirm, or record another unit to replace it."
        )
    if rule.unit_rule in ("STATED", "REQUIRED") and not rule.answer_unit:
        if rule.unit_rule == "STATED":
            notes.append("Unit stated in the question, but the answer unit is not recorded.")
        else:
            notes.append("Unit required, but the answer unit is not recorded, so the unit is not checked yet.")
    if rule.unit_rule == "REQUIRED" and rule.answer_unit and question.marks and question.marks > 1 and rule.unit_mark >= question.marks:
        notes.append("The unit mark is the whole question's marks, so a missing unit gives 0.")
    return notes


def answer_instruction(question: Question) -> str | None:
    """The line shown under a student's answer box, or None. Stated names
    the unit ("Answer in grams."); Required does not, because naming it
    would answer half the question."""
    if (question.question_type or "").strip() != "Numeric Entry":
        return None
    rule = marking_rule(question)
    if not uses_measured_marking(question, rule) or not rule.answer_unit:
        return None
    if rule.unit_rule == "STATED":
        return f"Answer in {units.unit_label(rule.answer_unit)}."
    if rule.unit_rule == "REQUIRED":
        return "Write the number and the unit."
    return None


# --- Answers in more than one box (#160, 23 Oct 2026) ----------------------
#
# A Numeric or Text Entry answer with several parts is written in the
# content as "21310;22410" (30 such questions in Class 5: the next two terms
# of a pattern, groups and remainder, fractions in order). The student used
# to get one box and had to know to type the ";". Now they get one box per
# part, and the screen joins them with ";" exactly as before, so marking is
# unchanged. How many parts is safe to show: it says nothing of the answer.

_BLANK_LABELS = re.compile(r"\bEnter\s+([A-Za-z][A-Za-z ]{0,30}(?:;\s*[A-Za-z][A-Za-z ]{0,30})+)", re.IGNORECASE)


def answer_blanks(question: Question) -> int:
    """How many boxes the answer goes in: the parts of the answer key."""
    if (question.question_type or "").strip() not in ("Numeric Entry", "Text Entry"):
        return 1
    parts = [p for p in (question.correct_answer or "").split(";") if p.strip()]
    return max(1, min(len(parts), 20))


def answer_blank_labels(question: Question) -> list[str] | None:
    """Names for the boxes when the question gives them ("Enter
    groups;remainder." -> ["Groups", "Remainder"]), else None."""
    count = answer_blanks(question)
    if count < 2:
        return None
    match = _BLANK_LABELS.search(question.stem or "")
    if match:
        labels = [part.strip().rstrip(".").strip() for part in match.group(1).split(";")]
        if len(labels) == count and all(labels):
            return [label[:1].upper() + label[1:] for label in labels]
    return _labels_from_key(question, count)


def _labels_from_key(question: Question, count: int) -> list[str] | None:
    """Box names from a key written with its labels ("Base 9; exponent 2" ->
    Base, Exponent), when every part has words before its value (#244). The
    stem already asks for those parts, so a label gives nothing away. A key
    whose parts are not all "words then a value" gets plain Part 1, Part 2."""
    parts = [p.strip() for p in (question.correct_answer or "").split(";") if p.strip()]
    if len(parts) != count:
        return None
    labels = []
    for part in parts:
        found = re.match(r"^([A-Za-z][A-Za-z ]{0,24}?)\s+[-+]?[\d(]", part)
        if not found:
            return None
        labels.append(found.group(1).strip())
    if len({label.lower() for label in labels}) != count:
        return None
    return [label[:1].upper() + label[1:] for label in labels]


def answer_needs_unit(question: Question) -> bool:
    """True when the child must write the unit (a REQUIRED unit that is
    recorded), so the answer box should offer letters, not a number pad."""
    rule = marking_rule(question)
    return rule.unit_rule == "REQUIRED" and bool(rule.answer_unit) and uses_measured_marking(question, rule)


def answer_unit_label(question: Question) -> str | None:
    """The unit the correct answer is in, in words, for showing the answer
    key ("500 grams"); None when the unit plays no part in marking."""
    rule = marking_rule(question)
    if rule.unit_rule == "NONE" or not rule.answer_unit or not uses_measured_marking(question, rule):
        return None
    key = units.parse_measurement(question.correct_answer)
    one = key is not None and key.unit is None and key.number == 1
    return units.unit_label(rule.answer_unit, plural=not one)  # "1 kilogram", "2 kilograms"


def grading_note_words(note: str | None, *, marks_lost: int | None = None) -> str | None:
    """A grading note as a sentence a student or teacher can read."""
    if note == WRONG_UNIT:
        return "Correct number, but in the wrong unit."
    if note == UNIT_MISSING:
        if marks_lost:
            word = "mark was" if marks_lost == 1 else "marks were"
            return f"Correct number, but the unit was missing, so {marks_lost} {word} taken off."
        return "Correct number, but the unit was missing."
    if note == BLANK:
        # Deliberately not "you did not answer": a child may have run out of
        # time, and the sentence has to be true either way. marks_lost is
        # ignored -- the whole question's marks were lost and saying so adds
        # nothing to a 0 the child can already see.
        return "Nothing was written or attached, so this earned no marks."
    if note == WITHDRAWN:
        # A-011. Said plainly, and without blame: the child did nothing
        # wrong, and may well have answered it.
        return "Your teacher took this question out of the practice, so it isn't counted either way."
    return None


def uses_measured_marking(question: Question, rule: MarkingRule) -> bool:
    """Whether the unit, tolerance and rounding fields decide this
    question's mark. Public, and named without an underscore, because
    scripts/apply_icse_unit_rules.py selects the questions it may change by
    this same test rather than by a question-type string of its own, which
    could drift away from what the marker actually does (A-047)."""
    if (question.question_type or "").strip() != "Numeric Entry":
        return False
    if len([p for p in (question.correct_answer or "").split(";") if p.strip()]) != 1:
        return False  # several blanks: not in this PR (#160)
    if rule.unit_rule in ("STATED", "REQUIRED") and rule.answer_unit:
        return True
    return (rule.tolerance is not None and rule.tolerance > 0) or rule.decimal_places is not None


def _mark_against(given: units.Measurement, expected: units.Measurement, rule: MarkingRule, marks: int) -> GradeResult:
    """One answer against one correct value."""
    # Rule NONE: the number alone is marked, even when the key itself
    # carries a unit.
    expected_unit = None if rule.unit_rule == "NONE" else (expected.unit or rule.answer_unit)
    given = units.Measurement(given.number, units.reads_as(given.written, given.unit, expected_unit), given.written)

    def same(number: Decimal) -> bool:
        return units.numbers_match(number, expected.number, tolerance=rule.tolerance, decimal_places=rule.decimal_places)

    if given.unit is None or expected_unit is None:
        # No unit written, or none to check against (rule NONE, or the
        # answer unit not yet recorded): the number decides. A unit written
        # where the answer has none is wrong (Ashalatha, 10 Nov 2026, rule 1:
        # "250 kg" or "₹250" for a count), unless it is the key's own.
        if given.unit is not None and expected_unit is None and given.unit != expected.unit:
            return GradeResult(False, 0)
        if not same(given.number):
            return GradeResult(False, 0)
        if given.unit is None and expected_unit is not None and rule.unit_rule == "REQUIRED":
            # Item 5: on a one-mark answer a missing required unit makes it
            # wrong; on a longer answer only the unit mark is lost.
            kept = 0 if marks <= 1 else max(marks - rule.unit_mark, 0)
            if kept >= marks:  # a unit mark of 0: nothing is lost
                return GradeResult(True, marks)
            return GradeResult(False, kept, UNIT_MISSING)
        return GradeResult(True, marks)

    if given.unit == expected_unit:
        return GradeResult(True, marks) if same(given.number) else GradeResult(False, 0)

    converted = units.convert(given.number, given.unit, expected_unit)
    if rule.allow_conversion and converted is not None:
        return GradeResult(True, marks) if same(converted) else GradeResult(False, 0)
    # Another unit, not allowed (or of another kind). Say why only when the
    # number itself was right ("250 kg" for 250 g), so the note never
    # suggests a wrong number was nearly right.
    return GradeResult(False, 0, WRONG_UNIT if same(given.number) else None)


def _variant_fits_unit(variant: str, key: str | None, rule: MarkingRule) -> bool:
    """Whether an Accepted Variant still counts once the unit is known.

    The variants this rules out are the ones that repeat the key's number
    in another unit ("6550 km" or "₹6550" when the key is 6550 metres):
    lists like Chapter 5's, which would keep a wrong unit right. A variant
    with no unit, the answer's own unit, words that are not a unit, or a
    different number in another unit ("2.05 kg" for 2050 g, "0.33 h" for 20
    minutes) was written on purpose as an equivalent and still counts, as
    does one that is the same amount within the question's own tolerance
    and rounding (found in review, 13 Oct 2026)."""
    written = units.parse_measurement(variant)
    if written is None and not rule.allow_conversion:
        # A mixed amount such as "2 kg 50 g" for an answer in grams: another
        # form of the answer, so only with Allow Conversion (rule 2).
        words = {units.unit_code(word) for word in re.findall(r"[A-Za-z]+", variant)} - {None}
        return not words or words == {rule.answer_unit}
    if written is None or written.unit is None or written.unit == rule.answer_unit:
        return True
    if not rule.allow_conversion:
        # Ashalatha, 10 Nov 2026 (rule 1): an amount in another unit counts
        # only when Allow Conversion is Yes, even when it is equal ("2.05 kg"
        # for 2050 g). The key's own unit, and no unit, still count.
        return False
    expected = units.parse_measurement(key)
    if expected is None:
        return True  # a key these rules cannot read: the author's list stands
    amount = units.convert(written.number, written.unit, rule.answer_unit)
    target = expected.number if expected.unit in (None, rule.answer_unit) else units.convert(expected.number, expected.unit, rule.answer_unit)
    if amount is not None and target is not None and units.numbers_match(
        amount, target, tolerance=rule.tolerance, decimal_places=rule.decimal_places
    ):
        return True
    return written.number != expected.number


def _grade_measured(question: Question, response: str, rule: MarkingRule) -> GradeResult:
    marks = question.marks
    if not response:
        return GradeResult(False, 0)
    # Accepted Variants always win: a listed variant written out exactly is
    # right, whatever the rules below would say ("2 kg 50 g"). Only the
    # variants: the key itself goes through the rules, or "12" would pass
    # as the key "12" where the unit is Required.
    checks_unit = rule.unit_rule != "NONE" and bool(rule.answer_unit)
    variants = [v for v in (question.accepted_variants or "").split("|") if v.strip()]
    if checks_unit:
        # Shailesh, 13 Oct 2026: once the unit is known, a variant written in
        # another unit no longer counts. Chapters 5 and 15 list every answer
        # in every unit ("6550|6550 mm|...|6550 km"), which would keep a
        # wrong unit right. A variant with no unit, the answer's own unit,
        # the same amount in another unit ("2.05 kg" for 2050 g), or words
        # that are not a unit ("2 kg 50 g", "6550 markers") still counts.
        # The key always counts.
        variants = [v for v in variants if _variant_fits_unit(v, question.correct_answer, rule)]
    if any(_same_text(response, v) for v in variants):
        return GradeResult(True, marks)
    candidates = [c for c in [question.correct_answer or ""] + variants if c and c.strip()]
    given = units.parse_measurement(response)
    if given is None and not checks_unit:
        # Not one number with a known unit, and no unit to check: marked the
        # way it always was (found in review: "60 km/h", "1/2", "$250").
        is_correct, score = _grade_answer_text(question, response)
        return GradeResult(is_correct, score)
    best = GradeResult(False, 0)
    for candidate in candidates:
        expected = units.parse_measurement(candidate)
        if expected is None:
            # A key these rules cannot read ("60 km/h", "1/2") is compared
            # the old way, so it can never make a question impossible.
            if _blank_matches(response, candidate, rule.answer_unit):
                return GradeResult(True, marks)
            continue
        if given is None:
            continue
        result = _mark_against(given, expected, rule, marks)
        if result.is_correct:
            return result
        # Keep the best of the wrong results: more marks first, then one
        # that can say why (a note) over one that cannot.
        if (result.score, result.note is not None) > (best.score, best.note is not None):
            best = result
    if given is None and best.score == 0:
        # An answer these rules cannot read at all ("60 km/h") is never
        # marked down by them: it gets what marking always gave it (found
        # in review, 13 Oct 2026).
        # Against the same filtered list, so a variant ruled out above (a
        # mixed form or another unit) cannot come back this way.
        if any(_blank_matches(response, candidate, rule.answer_unit) for candidate in candidates):
            return GradeResult(True, marks)
    return best


def answer_is_blank(response_text: str | None, *, has_file: bool) -> bool:
    """Whether a child gave nothing at all on this answer.

    Shared by mock papers (mock_sitting_service.hand_in, in four places)
    and practice (submit_attempt), so one rule decides both. A child who
    draws their working on paper and attaches the PDF has answered; they
    just did not type.
    Reading the typed text alone scored those answers 0 at hand-in, and an
    answer with a score is one no teacher may then mark, so the work was
    lost twice over (A-013, 23 Nov 2026).

    `has_file` is passed in rather than looked up here, so this stays
    arithmetic on what the caller already loaded: a caller marking a whole
    paper reads every attachment in one query, not one per answer.
    """
    return not (response_text or "").strip() and not has_file


def grade_answer_detail(question: Question, response_text: str | None) -> GradeResult:
    """grade_answer, with the reason for a unit mark lost or a wrong unit
    (GradeResult.note). submit_attempt records the note."""
    if question.auto_gradable:
        rule = marking_rule(question)
        if uses_measured_marking(question, rule):
            return _grade_measured(question, (response_text or "").strip(), rule)
    is_correct, score = _grade_answer_text(question, response_text)
    return GradeResult(is_correct, score)


def grade_answer(question: Question, response_text: str | None) -> tuple[bool | None, int | None]:
    """(is_correct, auto_score). See _grade_answer_text, and
    grade_answer_detail for measured answers. A unit mark lost on a
    REQUIRED unit gives is_correct False with a score above 0."""
    result = grade_answer_detail(question, response_text)
    return result.is_correct, result.score


# A measure in two units ("14 km 911 m", "8 kg 697 g") is typed in many
# harmless ways: no space, "and" between the parts, the unit spelt out. The
# answer is right when the same amounts are given in the same units (#234).
_COMPOUND_UNIT = {
    "km": "km", "kilometre": "km", "kilometres": "km", "kilometer": "km", "kilometers": "km",
    "m": "m", "metre": "m", "metres": "m", "meter": "m", "meters": "m",
    "cm": "cm", "centimetre": "cm", "centimetres": "cm", "centimeter": "cm", "centimeters": "cm",
    "mm": "mm", "millimetre": "mm", "millimetres": "mm",
    "kg": "kg", "kilogram": "kg", "kilograms": "kg",
    "g": "g", "gram": "g", "grams": "g", "gm": "g",
    "l": "l", "litre": "l", "litres": "l", "liter": "l", "liters": "l",
    "ml": "ml", "millilitre": "ml", "millilitres": "ml", "milliliter": "ml", "milliliters": "ml",
    "rs": "rs", "rupee": "rs", "rupees": "rs", "paise": "paise", "p": "paise",
    "h": "h", "hr": "h", "hrs": "h", "hour": "h", "hours": "h",
    "min": "min", "mins": "min", "minute": "min", "minutes": "min",
    "s": "s", "sec": "s", "secs": "s", "second": "s", "seconds": "s",
}
_COMPOUND_PART = re.compile(r"(\d+(?:\.\d+)?)\s*([a-z]+)")


def _compound_measure(text: str | None) -> list[tuple[Decimal, str]] | None:
    """[(amount, unit), ...] when the text is two or more amounts in known
    units and nothing else, else None."""
    lowered = re.sub(r"\b(and)\b|[,&]", " ", (text or "").lower())
    parts = _COMPOUND_PART.findall(lowered)
    if len(parts) < 2 or _COMPOUND_PART.sub("", lowered).strip():
        return None
    out = []
    for amount, unit in parts:
        canonical = _COMPOUND_UNIT.get(unit)
        if canonical is None:
            return None
        out.append((Decimal(amount).normalize(), canonical))
    return out


def _compound_measure_matches(response: str, question: Question) -> bool:
    given = _compound_measure(response)
    if given is None:
        return False
    return any(
        (expected := _compound_measure(candidate)) is not None and expected == given
        for candidate in _candidate_answers(question)
    )


def _grade_answer_text(question: Question, response_text: str | None) -> tuple[bool | None, int | None]:
    """Returns (is_correct, auto_score). (None, None) means "not auto-graded
    here" -- either the question isn't auto_gradable, or its question_type
    isn't one of the response shapes this function recognises (see module
    docstring). An unattempted (blank) response to an auto-gradable question
    is graded wrong, not skipped -- blueprint 8.2: "Unattempted answers
    receive zero.\""""
    if not question.auto_gradable:
        return None, None

    question_type = (question.question_type or "").strip()
    response = (response_text or "").strip()

    if question_type == "Single Select":
        is_correct = bool(response) and response.strip().upper() == (question.correct_answer or "").strip().upper()
    elif question_type == "Multi Select":
        given = {p.strip().upper() for p in response.split(",") if p.strip()}
        expected = {p.strip().upper() for p in (question.correct_answer or "").split(",") if p.strip()}
        is_correct = bool(given) and given == expected
    elif question_type in ("Numeric Entry", "Text Entry", "Ordering"):
        # Numeric/Text Entry's semicolon-joined blanks and Ordering's
        # semicolon-joined sequence share identical per-blank/per-position
        # matching (both order-sensitive, both tolerant of the same
        # formatting noise via _blank_matches) -- one branch, not two
        # copy-pasted ones.
        if not response:
            is_correct = False
        else:
            response_blanks = [p for p in response.split(";") if p.strip()]
            question_unit = None
            if question_type in ("Numeric Entry", "Ordering"):
                rule = marking_rule(question)
                if rule.answer_unit:
                    question_unit = rule.answer_unit
                elif rule.unit_rule == "REQUIRED":
                    question_unit = ANY_UNIT
                else:
                    question_unit = units_named_in(question.stem)
            is_correct = any(
                _blanks_match(response_blanks, [p for p in candidate.split(";") if p.strip()], question_unit)
                for candidate in _candidate_answers(question)
            ) or _compound_measure_matches(response, question)
    else:
        # Constructed Response and any other subjective/unrecognised type --
        # not auto-graded, don't guess.
        return None, None

    return is_correct, (question.marks if is_correct else 0)


def submit_attempt(db: Session, student: Student, attempt_id: str) -> Evaluation:
    attempt = _get_owned_attempt(db, student, attempt_id)

    # Idempotent submit (blueprint 8.1): a second call for an
    # already-submitted attempt just returns the existing evaluation rather
    # than re-grading or erroring, so a double-click or a retried request
    # never creates a duplicate.
    # A-016: the lock makes the check-then-insert below one step, so two
    # Submits cannot both decide there is no evaluation yet. SQLite ignores
    # row locks, so the test suite behaves exactly as before; on Postgres the
    # second request waits here and then takes the early return above it.
    # mock_sitting_service locks the sitting row for the same reason.
    db.query(Attempt).filter(Attempt.id == attempt.id).with_for_update().first()
    existing_evaluation = db.query(Evaluation).filter(Evaluation.attempt_id == attempt.id).first()
    if existing_evaluation:
        return existing_evaluation
    if attempt.status != "IN_PROGRESS":
        api_error(409, "ATTEMPT_LOCKED", "This attempt is no longer in progress.")

    activity = attempt.assignment_target.assignment.learning_activity
    # A-011 (#251, part 2): a question withdrawn while this attempt was open
    # is not counted at all -- not right, not wrong, and out of the total --
    # so no child is marked out of a question that was taken away from them.
    questions = servable_questions(db, activity.id)
    question_ids = {q.id for q in questions}
    questions_by_id = {q.id: q for q in questions}

    existing_answers = {a.question_id: a for a in db.query(AttemptAnswer).filter(AttemptAnswer.attempt_id == attempt.id).all()}

    # A-011: the child answered a question that was then withdrawn. The row
    # stays -- deleting a child's work to tidy a report would be worse than
    # the defect -- but it is named, so the teacher's queue, the result page
    # and the analytics grid can leave it alone. Without this its auto_score
    # is None, which needs_manual_grade reads as "a teacher must mark this",
    # and a withdrawn question would arrive in their queue.
    for _question_id, _answer in existing_answers.items():
        if _question_id not in question_ids:
            _answer.grading_note = WITHDRAWN
            _answer.is_correct = None

    # Imported here, not at the top: attachment_service imports this module,
    # so a module-level import would be a cycle (it imports
    # mock_sitting_service the same way).
    from app.services import attachment_service

    # Which answers have a PDF, in one query (A-043 reads the same "did the
    # child give anything" rule as the mock). An answer made below has none:
    # it was never touched at all.
    with_files = set(attachment_service.for_attempt_answers(db, [a.id for a in existing_answers.values()]))

    auto_score = 0
    max_score = 0
    any_unscored = False
    for question_id, question in questions_by_id.items():
        answer = existing_answers.get(question_id)
        if not answer:
            # Never-touched question -- treat as an unattempted (blank) response
            # so it's still scored, matching blueprint 8.2's "unattempted
            # answers receive zero" rather than silently excluding it from
            # max_score.
            answer = AttemptAnswer(attempt_id=attempt.id, question_id=question_id, response_text=None, max_score=question.marks)
            db.add(answer)

        result = grade_answer_detail(question, answer.response_text)
        is_correct, score = result.is_correct, result.score
        note = result.note
        if score is None and answer_is_blank(answer.response_text, has_file=answer.id in with_files):
            # A-043 (Shailesh, 24 Nov 2026): "blank means either the student
            # does not know the answer or did not have time to answer it,
            # either way it counts as not answered so it should be 0."
            # Nothing was written and nothing was drawn, so there is nothing
            # for a teacher to mark and the answer no longer waits in their
            # queue. The mock paper has done this since #166.
            #
            # Scoring it makes it a *marked* answer, and practice has
            # re-attempts where the mock has none, so three other places
            # read it differently from here. Each is handled, and together
            # they are the fix, not this line alone:
            #   * routes_learning's result withholds the model answer while
            #     the child can still answer (4 Oct 2026), or leaving a
            #     question blank becomes the way to read the key.
            #   * analytics_service does not let a blank flag a
            #     misconception: it says nothing about which mistake a child
            #     makes (the same rule #226 applied to mock blanks).
            #   * progress_service and standing_service now count it as 0,
            #     which is what the 26 Oct 2026 My Progress design asks for
            #     ("a question left blank in a handed-in attempt counts as
            #     0"). A child who re-attempts a set and skips a written
            #     question loses the teacher's earlier mark for it, exactly
            #     as already happens for an auto-marked question.
            is_correct, score, note = False, 0, BLANK
        answer.is_correct = is_correct
        answer.auto_score = score
        answer.grading_note = note
        max_score += question.marks
        if score is None:
            any_unscored = True
        else:
            auto_score += score

    now = datetime.now(UTC)
    attempt.status = "EVALUATED" if not any_unscored else "SUBMITTED"
    attempt.submitted_at = now
    attempt.assignment_target.status = "COMPLETED"

    evaluation = Evaluation(
        attempt_id=attempt.id,
        auto_score=auto_score,
        max_score=max_score,
        final_score=auto_score,
        review_status="AUTO_FINALISED" if not any_unscored else "PENDING_REVIEW",
        evaluated_at=now,
    )
    db.add(evaluation)
    try:
        db.commit()
    except IntegrityError:
        # A-016, the belt to the lock's braces. Evaluation.attempt_id is
        # unique, so if two Submits ever get past the lock above -- on a
        # database that does not take it, or through a path that does not
        # go through this function -- the loser returns the evaluation the
        # winner wrote rather than erroring. Grading is deterministic from
        # the saved answers, so the two would have agreed anyway.
        db.rollback()
        raced = db.query(Evaluation).filter(Evaluation.attempt_id == attempt.id).first()
        if raced is None:
            raise
        return raced
    db.refresh(evaluation)
    return evaluation


# --- Manual grading (1 Oct 2026) -------------------------------------------


def needs_manual_grade(answer: AttemptAnswer) -> bool:
    """True for an answer grade_answer left unscored on submit (auto_score
    IS NULL -- Constructed Response and any other non-auto-gradable type).
    These, and only these, are what a teacher marks; an auto-scored answer
    is never re-marked by hand (see AttemptAnswer.manual_score's comment).

    A withdrawn question (A-011) has no score either, but it is not the
    teacher's to mark: the question was taken out of the set."""
    return answer.auto_score is None and answer.grading_note != WITHDRAWN


def apply_manual_grades(
    db: Session,
    *,
    attempt: Attempt,
    grades: dict[str, int],
    grader_user_id: str,
) -> tuple[Evaluation, list[dict]]:
    """Records a teacher's marks for some or all of an attempt's unscored
    answers, then recomputes the attempt's Evaluation.

    `grades` maps question_id -> marks awarded. Partial submissions are
    fine (mark three answers now, the fourth later); re-marking an answer
    that already has a manual_score is a correction and simply replaces it
    -- including after the attempt is FINALISED, since a teacher who typed
    the wrong number must be able to fix it. Every change is returned as
    {questionId, previousScore, score, maxScore} so the route can write one
    audit row describing exactly what moved.

    Validation, all-or-nothing (nothing is written if any entry is bad):
      - the attempt must have been submitted (it has an Evaluation);
      - every question_id must be an answer on this attempt that needs a
        manual grade -- 422 for an auto-scored answer, 404-style 422 for a
        question that isn't on the attempt at all;
      - each score must be an integer in 0..that answer's own max_score
        (the snapshot taken at answer time, not today's Question.marks).

    Rollup: teacher_score = sum of manual_score over marked answers;
    final_score = auto_score + teacher_score. Once every answer that needs a
    manual grade has one, review_status flips PENDING_REVIEW -> FINALISED,
    the attempt moves SUBMITTED -> EVALUATED (the same status a fully
    auto-marked attempt gets on submit), and finalised_by/at are stamped.
    is_correct is set to "full marks or not" for a marked answer, so the
    existing correct/incorrect tallies (student result view, tracker) count
    it rather than leaving it permanently "pending".

    Does not commit -- the route logs its audit event and commits both in
    one transaction, audit_service.py's convention.
    """
    evaluation = db.query(Evaluation).filter(Evaluation.attempt_id == attempt.id).first()
    if not evaluation:
        api_error(422, "NOT_SUBMITTED", "This attempt hasn't been submitted yet.")
    if not grades:
        api_error(422, "VALIDATION_ERROR", "Enter at least one mark.")

    answers = {a.question_id: a for a in db.query(AttemptAnswer).filter(AttemptAnswer.attempt_id == attempt.id).all()}
    for question_id, score in grades.items():
        answer = answers.get(question_id)
        if answer is None:
            api_error(422, "VALIDATION_ERROR", "One of these questions isn't part of this attempt.")
        if not needs_manual_grade(answer):
            api_error(422, "NOT_MANUALLY_GRADABLE", "This answer was marked automatically and can't be re-marked by hand.")
        if isinstance(score, bool) or not isinstance(score, int):
            api_error(422, "VALIDATION_ERROR", "Marks must be a whole number.")
        if score < 0 or score > answer.max_score:
            api_error(
                422,
                "SCORE_OUT_OF_RANGE",
                f"Marks for this question must be between 0 and {answer.max_score}.",
            )

    now = datetime.now(UTC)
    changes: list[dict] = []
    for question_id, score in grades.items():
        answer = answers[question_id]
        previous = answer.manual_score
        answer.manual_score = score
        answer.is_correct = score == answer.max_score
        answer.graded_by_user_id = grader_user_id
        answer.graded_at = now
        changes.append({"questionId": question_id, "previousScore": previous, "score": score, "maxScore": answer.max_score})

    recompute_evaluation(evaluation, attempt, list(answers.values()), grader_user_id=grader_user_id, now=now)
    return evaluation, changes


def recompute_evaluation(
    evaluation: Evaluation,
    attempt: Attempt,
    answers: list[AttemptAnswer],
    *,
    grader_user_id: str,
    now: datetime,
) -> None:
    """The attempt's totals and status from its answers, after any change a
    teacher made (apply_manual_grades, apply_mark_reviews).

    final_score = auto_score + teacher_score, where teacher_score is the net
    change teachers made: each hand-marked answer counts its manual_score in
    place of its auto_score (0 for a Constructed Response). Unmarked written
    answers count 0, so final_score is provisional while any remain.

    Status:
      - an answer still needing a mark (a written answer not yet marked):
        PENDING_REVIEW, the attempt stays SUBMITTED;
      - otherwise, any answer marked or reviewed by a teacher: FINALISED,
        the attempt EVALUATED; finalised_by/at are stamped the first time;
      - otherwise (a teacher restored every automatic mark they had
        changed): AUTO_FINALISED again, finalised_by/at cleared.
    """
    marked = [a for a in answers if a.manual_score is not None]
    teacher_score = sum(a.manual_score - (a.auto_score or 0) for a in marked)
    evaluation.teacher_score = teacher_score if marked else None
    evaluation.final_score = evaluation.auto_score + teacher_score

    if any(needs_manual_grade(a) and a.manual_score is None for a in answers):
        evaluation.review_status = "PENDING_REVIEW"
        attempt.status = "SUBMITTED"
        evaluation.finalised_by_user_id = None
        evaluation.finalised_at = None
    elif marked:
        if evaluation.review_status != "FINALISED":
            evaluation.review_status = "FINALISED"
            evaluation.finalised_by_user_id = grader_user_id
            evaluation.finalised_at = now
        attempt.status = "EVALUATED"
    else:
        evaluation.review_status = "AUTO_FINALISED"
        evaluation.finalised_by_user_id = None
        evaluation.finalised_at = None
        attempt.status = "EVALUATED"


# --- Part and method marks on auto-marked answers (#163, 22 Oct 2026) -------

REVIEW_REASON_MAX_CHARS = 200


def can_review_marks(answer: AttemptAnswer) -> bool:
    """True for an answer a teacher may review: marked automatically and
    worth 2 or more marks. A one-mark answer is right or wrong (Ashalatha's
    item 5); a written answer is marked through apply_manual_grades."""
    return answer.auto_score is not None and (answer.max_score or 0) >= 2


def awaits_method_marks(answer: AttemptAnswer) -> bool:
    """An answer the Practice Tracker lists under Method Marks: the child
    typed working, the machine gave less than full marks, and no teacher
    has reviewed it yet. Never blocks the result: the automatic mark stands
    until a teacher changes it."""
    return (
        can_review_marks(answer)
        and bool((answer.working_text or "").strip())
        and answer.auto_score < answer.max_score
        and answer.manual_score is None
    )


@dataclass(frozen=True)
class MarkReview:
    """One teacher decision on one auto-marked answer. score None restores
    the automatic mark (the review is withdrawn); otherwise it is the mark
    that counts from now on, with reason required when it differs from the
    automatic mark."""

    score: int | None
    reason: str | None


def apply_mark_reviews(
    db: Session,
    *,
    attempt: Attempt,
    reviews: dict[str, MarkReview],
    grader_user_id: str,
) -> tuple[Evaluation, list[dict]]:
    """Records a teacher's review of some of an attempt's auto-marked
    answers (part and method marks), then recomputes its totals.

    Validation, all-or-nothing (nothing is written if any entry is bad):
      - the attempt has been submitted;
      - every question is an answer on this attempt that can_review_marks;
      - a score is a whole number in 0..the answer's own max_score;
      - a reason (trimmed, up to REVIEW_REASON_MAX_CHARS) is required when
        the score differs from the automatic mark; it may be given when the
        mark is kept ("Working checked; the final answer is wrong").

    The automatic mark (auto_score, is_correct's basis, grading_note) is
    never changed. is_correct follows the mark that counts: full marks or
    not. Restoring (score None) clears manual_score, the reason and who
    reviewed it, and is_correct goes back to the machine's verdict.

    Returns {questionId, previousScore, score, autoScore, maxScore, reason}
    per change for the audit row. Does not commit.
    """
    evaluation = db.query(Evaluation).filter(Evaluation.attempt_id == attempt.id).first()
    if not evaluation:
        api_error(422, "NOT_SUBMITTED", "This attempt hasn't been submitted yet.")
    if not reviews:
        api_error(422, "VALIDATION_ERROR", "Choose at least one answer to review.")

    answers = {a.question_id: a for a in db.query(AttemptAnswer).filter(AttemptAnswer.attempt_id == attempt.id).all()}
    cleaned: dict[str, tuple[int | None, str | None]] = {}
    for question_id, review in reviews.items():
        answer = answers.get(question_id)
        if answer is None:
            api_error(422, "VALIDATION_ERROR", "One of these questions isn't part of this attempt.")
        if not can_review_marks(answer):
            api_error(
                422,
                "NOT_REVIEWABLE",
                "Only answers worth 2 or more marks that were marked automatically can be reviewed.",
            )
        score = review.score
        reason = (review.reason or "").strip() or None
        if score is not None:
            if isinstance(score, bool) or not isinstance(score, int):
                api_error(422, "VALIDATION_ERROR", "Marks must be a whole number.")
            if score < 0 or score > answer.max_score:
                api_error(
                    422,
                    "SCORE_OUT_OF_RANGE",
                    f"Marks for this question must be between 0 and {answer.max_score}.",
                )
            if score != answer.auto_score and not reason:
                api_error(422, "REASON_REQUIRED", "Say why the mark is changed, so the student can read it.")
            if reason and len(reason) > REVIEW_REASON_MAX_CHARS:
                api_error(
                    422,
                    "VALIDATION_ERROR",
                    f"The reason can be up to {REVIEW_REASON_MAX_CHARS} characters.",
                )
        else:
            reason = None
        cleaned[question_id] = (score, reason)

    now = datetime.now(UTC)
    changes: list[dict] = []
    for question_id, (score, reason) in cleaned.items():
        answer = answers[question_id]
        previous = answer.manual_score
        if score is None:
            answer.manual_score = None
            answer.review_reason = None
            answer.graded_by_user_id = None
            answer.graded_at = None
            answer.is_correct = answer.auto_score == answer.max_score
        else:
            answer.manual_score = score
            answer.review_reason = reason
            answer.graded_by_user_id = grader_user_id
            answer.graded_at = now
            answer.is_correct = score == answer.max_score
        changes.append(
            {
                "questionId": question_id,
                "previousScore": previous,
                "score": score,
                "autoScore": answer.auto_score,
                "maxScore": answer.max_score,
                "reason": reason,
            }
        )

    recompute_evaluation(evaluation, attempt, list(answers.values()), grader_user_id=grader_user_id, now=now)
    return evaluation, changes


def get_result(db: Session, attempt_id: str) -> Evaluation | None:
    return db.query(Evaluation).filter(Evaluation.attempt_id == attempt_id).first()


def resolve_teacher_school_and_assignable_check(db: Session, teacher: Teacher) -> School:
    school = db.get(School, teacher.school_id)
    if not school:
        api_error(404, "NOT_FOUND", "That school couldn't be found.")
    return school
