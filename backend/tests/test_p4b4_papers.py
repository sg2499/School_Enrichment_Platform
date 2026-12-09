"""Phase 4 Batch 4 (9 Dec 2026): A-049, A-029, and #263's server half.

A-049 (P4-D11): Mock Papers is kept in every menu, but no screen promises a
paper that cannot be built. The sections list says, per section, whether its
course has any approved question for papers (`canBuildPapers`); a student's
list says whether their class can be set one at all (`papersCanBeSet`).
Every mock pattern today is CBSE Class 5 (#266), so for an ICSE school both
are false.

A-029: a student's list of papers is read in a fixed number of queries,
however many papers the school has, and returns exactly what it did.

#263 (P4-D12): the school calendar's entries carry the chapter's own course,
so Assign Practice can offer only what the server will accept.
"""
import json
from datetime import timedelta

from sqlalchemy import event

from app.models import Student
from app.models.papers import QuestionPattern
from app.services import mock_paper_service
from app.services import mock_sitting_service as sit
from app.services.practice_access_service import resolve_viewer
from tests.test_learning import _login, _make_sectioned_student
from tests.test_mock_papers import _world
from tests.test_mock_sittings import SMALL, T0, T1, WRITTEN, _paper


def _as(client, user, role):
    return {**_login(client, user.email), "x-auth-role": role}


# --- A-049 -----------------------------------------------------------------------------------------


def test_a_section_says_whether_a_paper_can_be_built_for_its_course(client, db_session):
    db = db_session
    ready = _world(db, "P4B4A", students=1)
    bare = _world(db, "P4B4B", students=1, patterns=False)
    assert db.query(QuestionPattern).filter(
        QuestionPattern.board_course_id == bare["chapter"].board_course_id, QuestionPattern.status == "APPROVED"
    ).count() == 0

    for world, expected in ((ready, True), (bare, False)):
        response = client.get("/api/mock-papers/sections", headers=_as(client, world["teacher"].user, "TEACHER"))
        assert response.status_code == 200, response.text
        (section,) = [s for s in response.json()["sections"] if s["key"] == world["scope"]]
        assert section["canBuildPapers"] is expected, world["scope"]


def test_a_course_whose_questions_are_all_unapproved_cannot_build_a_paper(client, db_session):
    db = db_session
    w = _world(db, "P4B4C", students=1)
    db.query(QuestionPattern).filter(QuestionPattern.board_course_id == w["chapter"].board_course_id).update(
        {QuestionPattern.status: "DRAFT"}, synchronize_session=False
    )
    db.commit()
    response = client.get("/api/mock-papers/sections", headers=_as(client, w["teacher"].user, "TEACHER"))
    (section,) = [s for s in response.json()["sections"] if s["key"] == w["scope"]]
    assert section["canBuildPapers"] is False


def test_a_student_list_says_whether_their_class_can_be_set_a_paper(client, db_session):
    db = db_session
    ready = _world(db, "P4B4D", students=1)
    bare = _world(db, "P4B4E", students=1, patterns=False)
    for world, expected in ((ready, True), (bare, False)):
        (student,) = world["students"]
        response = client.get("/api/my-papers", headers=_as(client, student.user, "STUDENT"))
        assert response.status_code == 200, response.text
        assert response.json() == {"papers": [], "papersCanBeSet": expected}

    # A section no teacher has ever been given has no course to set a paper in.
    alone = _make_sectioned_student(db, ready["school"], "p4b4d-z", class_name="5", section="Z")
    db.commit()
    response = client.get("/api/my-papers", headers=_as(client, alone.user, "STUDENT"))
    assert response.json()["papersCanBeSet"] is False


# --- A-029 -----------------------------------------------------------------------------------------


def _written(db, w):
    """3-mark places become written answers a teacher marks (as in
    test_mock_sittings.test_a_written_answer_still_waits_for_the_teacher)."""
    for p in db.query(QuestionPattern).filter(QuestionPattern.board_course_id == w["chapter"].board_course_id,
                                              QuestionPattern.marks == 3):
        spec = json.loads(p.spec_json)
        keep = {k: spec[k] for k in ("code", "chapter", "skill", "difficulty", "competency") if k in spec}
        p.spec_json, p.question_type = json.dumps({**keep, **WRITTEN}), "Constructed Response"
    db.commit()


def _b_paper(db, w):
    """A paper for section 5B, made by 5B's teacher."""
    viewer = resolve_viewer(db, w["other"].user)
    scope = mock_paper_service.analytics_service.parse_scope(w["scope"].replace("|A|", "|B|"))
    paper = mock_paper_service.create_draft(
        db, viewer, scope, title="Practice", raw_format=SMALL, format_id=None, chapter_ids=[w["chapter"].id],
        opens_at=T0, closes_at=T0 + timedelta(hours=3),
    )
    mock_paper_service.approve(db, viewer, paper.id, now=T0 - timedelta(hours=1))
    db.commit()
    return paper


def test_a_students_paper_list_holds_exactly_the_right_rows(db_session):
    """Guard for A-029: which papers a child sees, in which order, with what
    sitting, score and waiting count. Written against the code before the
    change and unchanged by it."""
    db = db_session
    w = _world(db, "P4B4F", students=1)
    _written(db, w)
    (a,) = w["students"]

    untouched, _t = _paper(db, w, SMALL)                     # 5A, never started
    handed_in, _t = _paper(db, w, SMALL)                     # 5A, handed in, one written answer waiting
    timed_out, _t = _paper(db, w, SMALL)                     # 5A, started and left: handed in by time on listing
    withdrawn, teacher = _paper(db, w, SMALL)                # 5A, withdrawn before it opened
    moved_in = _b_paper(db, w)                               # 5B, but this child has a version of it
    not_mine = _b_paper(db, w)                               # 5B, nothing to do with this child
    for k, paper in enumerate((untouched, handed_in, timed_out, withdrawn, moved_in, not_mine)):
        paper.opens_at = T0 - timedelta(minutes=k)           # a fixed order: newest opening first
    db.commit()
    mock_paper_service.ensure_version(db, moved_in, a)
    mock_paper_service.withdraw(db, teacher, withdrawn.id, "Set by mistake.", now=T0 - timedelta(hours=2))
    db.commit()

    view = sit.start(db, a, handed_in.id, now=T1)
    writing = T1 + timedelta(minutes=6)
    written = view["sections"][1]["places"][0]["halves"][0]["parts"][0]
    sit.save_answer(db, a, handed_in.id, written["id"], "My working and answer.", now=writing)
    sit.submit(db, a, handed_in.id, now=writing + timedelta(minutes=1))
    sit.start(db, a, timed_out.id, now=T1)
    db.commit()

    # Mid-sitting: open papers, one still being sat.
    during = T1 + timedelta(minutes=10)
    rows = sit.student_papers(db, a, now=during)
    assert [(r["id"], r["status"], r["sitting"], r["score"], r["waiting"]) for r in rows] == [
        (untouched.id, "OPEN", None, None, 0),
        (handed_in.id, "OPEN", "SUBMITTED", 0, 1),
        (timed_out.id, "OPEN", "IN_PROGRESS", None, 0),
        (moved_in.id, "OPEN", None, None, 0),
    ]

    later = T0 + timedelta(hours=4)
    rows = sit.student_papers(db, a, now=later)
    assert [(r["id"], r["sitting"], r["score"], r["waiting"]) for r in rows] == [
        (untouched.id, None, None, 0),
        (handed_in.id, "SUBMITTED", 0, 1),
        (timed_out.id, "SUBMITTED", 0, 0),
        (moved_in.id, None, None, 0),
    ]
    assert all(r["status"] == "CLOSED" for r in rows)

    # A child who has left (inactive) sees nothing of their old section's papers.
    gone = db.query(Student).filter(Student.student_code == "STU-p4b4f-gone").one()
    assert sit.student_papers(db, gone, now=later) == []
    # The 5B child sees only 5B's papers.
    b0 = db.query(Student).filter(Student.student_code == "STU-p4b4f-b0").one()
    assert [r["id"] for r in sit.student_papers(db, b0, now=later)] == [moved_in.id, not_mine.id]


def _statements(db, call):
    seen = []

    def count(conn, cursor, statement, *args):
        seen.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        call()
    finally:
        event.remove(engine, "before_cursor_execute", count)
    return len(seen)


def _school_with_papers(db, sx, n):
    w = _world(db, sx, students=1)
    _written(db, w)
    (a,) = w["students"]
    for i in range(n):
        paper, _t = _paper(db, w, SMALL)
        view = sit.start(db, a, paper.id, now=T1)
        writing = T1 + timedelta(minutes=6)
        written = view["sections"][1]["places"][0]["halves"][0]["parts"][0]
        sit.save_answer(db, a, paper.id, written["id"], "Working.", now=writing)
        sit.submit(db, a, paper.id, now=writing + timedelta(minutes=1))
        moved = _b_paper(db, w)
        mock_paper_service.ensure_version(db, moved, a)
        db.commit()
    return a


def test_a_students_paper_list_takes_the_same_queries_for_3_papers_as_for_9(db_session):
    db = db_session
    few = _school_with_papers(db, "P4B4G", 3)
    many = _school_with_papers(db, "P4B4H", 9)
    later = T0 + timedelta(hours=4)
    assert len(sit.student_papers(db, few, now=later)) == 6
    assert len(sit.student_papers(db, many, now=later)) == 18
    db.commit()
    small = _statements(db, lambda: sit.student_papers(db, few, now=later))
    large = _statements(db, lambda: sit.student_papers(db, many, now=later))
    assert small == large, f"{small} queries for 6 papers, {large} for 18"


# --- #263 ------------------------------------------------------------------------------------------


def test_a_calendar_entry_carries_its_chapters_own_course(client, db_session):
    """Assign Practice offers a chapter only for a section of the chapter's
    own course: that is what the server accepts (routes_learning.py,
    teacher_may_currently_act_on with chapter.board_course_id). The calendar
    entry's course is not checked against its chapter's when it is made, so
    the page is sent the chapter's."""
    db = db_session
    w = _world(db, "P4B4I", students=1)
    elsewhere = _world(db, "P4B4K", students=1, patterns=False)  # another course
    teacher_headers = _as(client, w["teacher"].user, "TEACHER")
    from app.models.curriculum import SchoolCurriculumMap

    # The entry names one course and its chapter belongs to another.
    entry_course = elsewhere["chapter"].board_course_id
    assert entry_course != w["chapter"].board_course_id
    db.add(SchoolCurriculumMap(school_id=w["school"].id, board_course_id=entry_course,
                               chapter_id=w["chapter"].id, class_name="5", sequence=1))
    db.commit()
    response = client.get("/api/curriculum-admin/school-curriculum-maps", headers=teacher_headers)
    assert response.status_code == 200, response.text
    (entry,) = response.json()["schoolCurriculumMaps"]
    assert entry["boardCourseId"] == entry_course
    assert entry["chapterBoardCourseId"] == w["chapter"].board_course_id


def test_a_teacher_cannot_set_practice_from_a_course_they_do_not_teach(client, db_session):
    """Guard (#263): narrowing Assign Practice is a convenience; the server's
    refusal is the rule (test_learning.py covers it in detail). #263's own
    case: a chapter of a course this teacher of 5A does not teach."""
    from tests import test_learning
    from tests.test_learning import _published_single_activity

    test_learning._CHAPTER_NUM.setdefault("P4B4J7", 301)  # unused elsewhere (231-, 241-, 271-, 281 are)
    db = db_session
    w = _world(db, "P4B4J", students=1)
    elsewhere = _published_single_activity(db, "P4B4J7")
    db.commit()
    response = client.post(
        "/api/learning/assignments",
        json={"learningActivityId": elsewhere.id, "className": "5", "section": "A"},
        headers=_as(client, w["teacher"].user, "TEACHER"),
    )
    assert response.status_code == 403
    assert response.json()["detail"]["message"] == "You're not the current teacher for this class, section and subject."
