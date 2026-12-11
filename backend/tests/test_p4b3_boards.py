"""Phase 4 Batch 3 (8 Dec 2026): A-025, A-048, A-051, NEW-G6-1, NEW-R3S3-2.

A-025: the school's board was matched two ways. Curriculum Studio used the
board family (CISCE, ICSE and ISC are one board), while Question Bank, the
setup template and the setup check matched the exact code. So a school
saved as "ICSE" saw its chapters in one place and nothing in the others.

A-048 (P4-D9): people read "ICSE" in all four logins. "CISCE" stays only as
the stored code.

A-051 (P4-D10): a school sees approved counts only, with no figure for
Krama's review backlog.

NEW-G6-1: a school admin adding another board's chapter, or one that is not
published, to its calendar was told why, which confirmed the chapter exists.
It now reads like a made-up id. A Super Admin also can no longer put one
board's chapter on another board's school (found at PLAN).
"""
import io

from openpyxl import load_workbook

from app.models import (
    Board,
    BoardCourse,
    Chapter,
    ClassLevel,
    ConceptLesson,
    CurriculumVersion,
    Discipline,
    QuestionPattern,
    School,
)
from tests.own_code import signed_in_super_admins_code
from tests.test_learning import (
    _add_question,
    _get_or_create_board_course,
    _login,
    _make_chapter_with_skills,
    _make_school,
    _make_school_admin,
    _make_super_admin,
)

MADE_UP = "00000000-0000-0000-0000-000000000000"
CHAPTER_GONE = "That chapter couldn't be found. It may have been removed."
SUBJECT_GONE = "That subject couldn't be found for this board and class."


def _cisce(db) -> Board:
    board = db.query(Board).filter(Board.code == "CISCE").first()
    if not board:
        board = Board(code="CISCE", display_name="ICSE")
        db.add(board)
        db.flush()
    return board


def _cisce_chapter(db, sx: str, *, course_name: str | None = None):
    """A published CISCE Class 5 chapter on a course of its own, with one
    published skill and one published question."""
    _get_or_create_board_course(db, f"{sx}-base")  # Class 5, Mathematics
    board = _cisce(db)
    level = db.query(ClassLevel).filter(ClassLevel.code == "5").one()
    discipline = db.query(Discipline).filter(Discipline.code == "MATHEMATICS").one()
    course = BoardCourse(
        board_id=board.id, class_level_id=level.id, code=f"I-{sx}", display_name=course_name or "Mathematics", status="PUBLISHED"
    )
    version = CurriculumVersion(board_id=board.id, code=f"CV-I-{sx}", label=f"CV-I-{sx}", status="PUBLISHED")
    db.add_all([course, version])
    db.flush()
    chapter = Chapter(
        discipline_id=discipline.id, board_course_id=course.id, curriculum_version_id=version.id,
        code=f"CH-I-{sx}", chapter_no=1, title=f"ICSE Chapter {sx}", status="PUBLISHED",
    )
    db.add(chapter)
    db.flush()
    skill = ConceptLesson(chapter_id=chapter.id, code=f"SI-{sx}", title=f"ICSE Skill {sx}", sequence=1, status="PUBLISHED")
    db.add(skill)
    db.flush()
    _add_question(db, skill, f"I-{sx}-Q1", assignment_code="X")
    db.commit()
    return chapter, course


def _super(client, db, sx):
    sa = _make_super_admin(db, sx)
    client.cookies.clear()
    return {**_login(client, sa.email), "x-auth-role": "SUPER_ADMIN"}


def _school_admin(client, db, sx, board):
    school = _make_school(db, sx)
    school.board = board
    db.commit()
    admin = _make_school_admin(db, school, sx)
    client.cookies.clear()
    return school, {**_login(client, admin.email), "x-auth-role": "ADMIN"}


def _ids(body) -> set[str]:
    return {c["id"] for c in body["chapters"]}


# --- the label ----------------------------------------------------------------------------------


def test_board_label_reads_icse_for_the_cisce_family_and_keeps_anything_else():
    from app.api.school_scope import board_label

    assert [board_label(x) for x in ("CISCE", "icse", " ISC ", "CBSE", "cbse / ncert")] == ["ICSE", "ICSE", "ICSE", "CBSE", "CBSE"]
    assert board_label("Board TPL1") == "Board TPL1"
    assert board_label(None) == "" and board_label("  ") == ""


# --- A-025: one rule for the school's board -------------------------------------------------------


def test_a_school_saved_as_icse_sees_its_cisce_chapters_in_the_question_bank(client, db_session):
    chapter, _course = _cisce_chapter(db_session, "b3qb1")
    _school, headers = _school_admin(client, db_session, "b3qb1", "ICSE")
    body = client.get("/api/overview/question-bank", headers=headers).json()
    assert chapter.id in _ids(body)
    preview = client.get(f"/api/overview/question-bank/chapters/{chapter.id}/preview", headers=headers)
    assert preview.status_code == 200, preview.text


def test_a_cbse_school_still_sees_no_cisce_chapter(client, db_session):
    """(guard)"""
    chapter, _course = _cisce_chapter(db_session, "b3qb2")
    cbse, _c = _make_chapter_with_skills(db_session, "B3QB2")
    _school, headers = _school_admin(client, db_session, "b3qb2", "CBSE")
    ids = _ids(client.get("/api/overview/question-bank", headers=headers).json())
    assert cbse.id in ids and chapter.id not in ids
    assert client.get(f"/api/overview/question-bank/chapters/{chapter.id}/preview", headers=headers).status_code == 404


def test_a_school_whose_board_matches_no_board_sees_nothing_not_everything(client, db_session):
    """(guard) The family rule must not widen a misspelt board to every
    board: nothing at all in Question Bank."""
    _cisce_chapter(db_session, "b3qb3")
    _make_chapter_with_skills(db_session, "B3QB3")
    _school, headers = _school_admin(client, db_session, "b3qb3", "IGCSE")
    assert client.get("/api/overview/question-bank", headers=headers).json()["chapters"] == []


def test_the_setup_template_of_a_school_saved_as_icse_lists_its_subjects(client, db_session):
    _cisce_chapter(db_session, "b3tp1", course_name="Mathematics B3TP1")
    _school, headers = _school_admin(client, db_session, "b3tp1", "ICSE")
    wb = load_workbook(io.BytesIO(client.get("/api/roster/setup-template", headers=headers).content))
    assert "Mathematics B3TP1" in [c.value for c in wb["Lists"]["B"]]


def test_the_setup_check_of_a_school_saved_as_icse_finds_its_courses(db_session):
    from app.services.school_setup_service import _courses, _key

    _chapter, course = _cisce_chapter(db_session, "b3sc1", course_name="Mathematics B3SC1")
    school = _make_school(db_session, "b3sc1")
    school.board = "ICSE"
    db_session.commit()
    assert [c.id for c in _courses(db_session, school).get(("5", _key("Mathematics B3SC1")), [])] == [course.id]
    school.board = "IGCSE"  # (guard) a board Krama doesn't have resolves nothing
    assert _courses(db_session, school) == {}


# --- A-048: people read ICSE ----------------------------------------------------------------------


def test_the_question_bank_preview_and_patterns_say_icse(client, db_session):
    chapter, course = _cisce_chapter(db_session, "b3lb1")
    skill = db_session.query(ConceptLesson).filter(ConceptLesson.chapter_id == chapter.id).one()
    db_session.add(
        QuestionPattern(
            code="B3LB1-P", board_course_id=course.id, chapter_id=chapter.id, concept_lesson_id=skill.id,
            question_type="Numeric Entry", marks=1, spec_json="{}", spec_sha256="x" * 64, status="APPROVED",
        )
    )
    db_session.commit()
    headers = _super(client, db_session, "b3lb1")
    bank = client.get("/api/overview/question-bank", headers=headers).json()
    assert next(c for c in bank["chapters"] if c["id"] == chapter.id)["board"] == "ICSE"
    preview = client.get(f"/api/overview/question-bank/chapters/{chapter.id}/preview", headers=headers).json()
    assert preview["chapter"]["board"] == "ICSE"
    patterns = client.get("/api/overview/patterns", headers=headers).json()
    assert next(c for c in patterns["chapters"] if c["id"] == chapter.id)["board"] == "ICSE"
    assert "CISCE" not in str(bank) + str(preview) + str(patterns)


def test_settings_usage_and_curriculum_lookups_say_icse(client, db_session):
    """NEW-R3S3-2: the Super Admin's Settings header read "BOARDS: CBSE, CISCE"."""
    chapter, course = _cisce_chapter(db_session, "b3lb2")
    school = _make_school(db_session, "b3lb2")
    school.board = "CISCE"
    db_session.commit()
    headers = _super(client, db_session, "b3lb2")

    boards = client.get("/api/overview/platform", headers=headers).json()["platform"]["boards"]
    assert "ICSE" in boards and "CISCE" not in boards and len(boards) == len(set(boards))

    usage = client.get("/api/overview/usage", headers=headers).json()
    assert next(s for s in usage["schools"] if s["id"] == school.id)["board"] == "ICSE"

    lookup = client.get("/api/curriculum-admin/boards", headers=headers).json()["boards"]
    assert next(b for b in lookup if b["code"] == "CISCE")["name"] == "ICSE"

    schools = client.get("/api/curriculum-admin/schools", headers=headers).json()["schools"]
    row = next(s for s in schools if s["id"] == school.id)
    assert row["boardName"] == "ICSE" and row["boardIds"] and _cisce(db_session).id in row["boardIds"]

    courses = client.get("/api/curriculum-admin/board-courses", headers=headers).json()["boardCourses"]
    assert next(c for c in courses if c["id"] == course.id)["boardName"] == "ICSE"
    listed = client.get("/api/curriculum-admin/chapters", headers=headers, params={"board_id": course.board_id}).json()
    assert next(c for c in listed["chapters"] if c["id"] == chapter.id)["boardName"] == "ICSE"
    one = client.get(f"/api/curriculum-admin/chapters/{chapter.id}", headers=headers).json()
    assert one["boardName"] == "ICSE"


def test_the_schools_screens_say_icse_and_accept_it(client, db_session):
    _cisce(db_session)
    _get_or_create_board_course(db_session, "b3lb3")
    # Another test leaves a board coded "ICSE" in the shared database; on a
    # real Krama there is one board per family. Set it aside for this test.
    stray = db_session.query(Board).filter(Board.code == "ICSE").all()
    for board in stray:
        board.is_active = False
    db_session.commit()
    headers = _super(client, db_session, "b3lb3")

    listed = client.get("/api/schools-admin", headers=headers).json()
    assert next(b for b in listed["boards"] if b["code"] == "CISCE")["name"] == "ICSE"

    made = client.post(
        "/api/schools-admin",
        headers=headers,
        json={"name": "B3 Hill School", "board": "ICSE", "city": "Pune", "adminFullName": "Rina Das", "adminEmail": "rina.b3@example.com",
              "ownCode": signed_in_super_admins_code(client, db_session)},  # R4-2
    )
    assert made.status_code == 200, made.text
    assert made.json()["school"]["board"] == "CISCE" and made.json()["school"]["boardName"] == "ICSE"
    school_id = made.json()["school"]["id"]
    assert db_session.get(School, school_id).board == "CISCE"
    detail = client.get(f"/api/schools-admin/{school_id}", headers=headers).json()
    assert detail["school"]["boardName"] == "ICSE"

    refused = client.patch(f"/api/schools-admin/{school_id}", headers=headers, json={"board": "IB"})
    assert refused.status_code == 422
    message = refused.json()["detail"]["message"]
    assert "ICSE" in message and "CISCE" not in message
    for board in stray:
        board.is_active = True
    db_session.commit()


def test_a_board_change_refusal_names_the_board_people_know(client, db_session):
    from tests.test_learning import _assign_teacher_section, _make_teacher

    course, _d, _v = _get_or_create_board_course(db_session, "b3lb4")  # CBSE
    _cisce(db_session)
    school = _make_school(db_session, "b3lb4")
    teacher = _make_teacher(db_session, school, "b3lb4")
    _assign_teacher_section(db_session, teacher, course.id, "A")
    db_session.commit()
    headers = _super(client, db_session, "b3lb4")
    moved = client.patch(f"/api/schools-admin/{school.id}", headers=headers, json={"board": "CISCE"})
    assert moved.status_code == 422
    assert moved.json()["detail"]["message"].endswith("so its board can't be changed to ICSE until those are moved.")


def test_the_setup_check_names_the_board_as_icse(client, db_session):
    from tests.test_roster_templates import _fill
    from tests.test_school_setup import _post

    _cisce_chapter(db_session, "b3sc2")
    _school, headers = _school_admin(client, db_session, "b3sc2", "CISCE")
    template = client.get("/api/roster/setup-template", headers=headers).content
    data = _fill(template, "Teachers", [("Uma Sen", "uma.b3sc2@example.com", "9876500077", "Astronomy", "5A")])
    checked = _post(client, headers, "setup/check", data)
    assert checked.status_code == 200, checked.text
    messages = [p["message"] for p in checked.json()["problems"]]
    assert any("for ICSE Class 5" in m for m in messages), messages
    assert not any("CISCE" in m for m in messages), messages


# --- A-051: a school sees approved counts only ----------------------------------------------------


def _mixed_chapter(db, sx):
    """Skill 1: one approved question, one in review. Skill 2, not published
    itself: one draft question and one approved. A chapter-wide practice set
    can give a student an approved question from a skill that is not
    published, so that one counts."""
    chapter, (s1, s2) = _make_chapter_with_skills(db, sx, n_skills=2)
    q1 = _add_question(db, s1, f"{sx}-Q1", assignment_code="X")
    q2 = _add_question(db, s1, f"{sx}-Q2", assignment_code="X")
    q3 = _add_question(db, s2, f"{sx}-Q3", assignment_code="X")
    q4 = _add_question(db, s2, f"{sx}-Q4", assignment_code="X")
    q1.difficulty, q2.difficulty, q3.difficulty, q4.difficulty = 1, 2, 3, 4
    q2.status = "SME_REVIEW"
    q3.status = "DRAFT"
    q4.status = "APPROVED"
    s2.status = "DRAFT"
    db.commit()
    return chapter


def test_a_school_admins_question_bank_carries_no_unapproved_figure(client, db_session):
    chapter = _mixed_chapter(db_session, "B3AP1")
    _school, headers = _school_admin(client, db_session, "b3ap1", "CBSE")
    body = client.get("/api/overview/question-bank", headers=headers).json()
    item = next(c for c in body["chapters"] if c["id"] == chapter.id)
    assert (item["questions"], item["approved"], item["skillCount"]) == (2, 2, 2)
    assert item["byDifficulty"] == {"1": 1, "4": 1}
    assert [(s["code"], s["questions"], s["approved"]) for s in item["skills"]] == [("SB3AP1-01", 1, 1), ("SB3AP1-02", 1, 1)]
    assert body["totals"]["questions"] == body["totals"]["approved"]
    preview = client.get(f"/api/overview/question-bank/chapters/{chapter.id}/preview", headers=headers).json()
    assert preview["total"] == 2


def test_a_super_admins_question_bank_is_unchanged(client, db_session):
    """(guard)"""
    chapter = _mixed_chapter(db_session, "B3AP2")
    headers = _super(client, db_session, "b3ap2")
    item = next(c for c in client.get("/api/overview/question-bank", headers=headers).json()["chapters"] if c["id"] == chapter.id)
    assert (item["questions"], item["approved"], item["inReview"], item["skillCount"]) == (4, 2, 1, 2)


def test_a_school_admins_chapter_counts_are_ready_questions_only(client, db_session):
    chapter = _mixed_chapter(db_session, "B3AP3")
    _school, headers = _school_admin(client, db_session, "b3ap3", "CBSE")
    listed = client.get("/api/curriculum-admin/chapters", headers=headers).json()["chapters"]
    assert next(c for c in listed if c["id"] == chapter.id)["questionCount"] == 2
    one = client.get(f"/api/curriculum-admin/chapters/{chapter.id}", headers=headers).json()
    assert one["questionCount"] == 2
    assert [(lesson["code"], lesson["questionCount"]) for lesson in one["conceptLessons"]] == [("SB3AP3-01", 1), ("SB3AP3-02", 1)]


# --- NEW-G6-1: the calendar refuses like a made-up id ---------------------------------------------


def _map(client, headers, chapter_id, course_id, **extra):
    return client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        headers=headers,
        json={"boardCourseId": course_id, "chapterId": chapter_id, "className": "5", **extra},
    )


def _answer(response):
    detail = dict(response.json()["detail"])
    detail.pop("requestId", None)
    return response.status_code, detail


def test_a_school_admin_adding_another_boards_chapter_reads_like_a_made_up_id(client, db_session):
    icse, icse_course = _cisce_chapter(db_session, "b3g1")
    cbse, _c = _make_chapter_with_skills(db_session, "B3G1")
    _school, headers = _school_admin(client, db_session, "b3g1", "CBSE")
    made_up = _map(client, headers, MADE_UP, cbse.board_course_id)
    assert _answer(made_up) == (404, {"code": "NOT_FOUND", "message": CHAPTER_GONE, "details": {}})
    assert _answer(_map(client, headers, icse.id, icse_course.id)) == _answer(made_up)
    assert _answer(_map(client, headers, icse.id, cbse.board_course_id)) == _answer(made_up)
    # Its own chapter with another board's subject: the subject reads as made up.
    made_up_subject = _map(client, headers, cbse.id, MADE_UP)
    assert _answer(made_up_subject) == (404, {"code": "NOT_FOUND", "message": SUBJECT_GONE, "details": {}})
    assert _answer(_map(client, headers, cbse.id, icse_course.id)) == _answer(made_up_subject)


def test_a_school_admin_adding_an_unpublished_chapter_or_edition_reads_like_a_made_up_id(client, db_session):
    draft, _c = _make_chapter_with_skills(db_session, "B3G2D")
    draft.status = "REVIEW"
    unrolled, _c2 = _make_chapter_with_skills(db_session, "B3G2V")
    db_session.get(CurriculumVersion, unrolled.curriculum_version_id).status = "DRAFT"
    db_session.commit()
    _school, headers = _school_admin(client, db_session, "b3g2", "CBSE")
    made_up = _answer(_map(client, headers, MADE_UP, draft.board_course_id))
    assert _answer(_map(client, headers, draft.id, draft.board_course_id)) == made_up
    assert _answer(_map(client, headers, unrolled.id, unrolled.board_course_id)) == made_up


def test_a_super_admin_keeps_the_precise_wording_for_an_unpublished_chapter(client, db_session):
    """(guard)"""
    draft, _c = _make_chapter_with_skills(db_session, "B3G3")
    draft.status = "REVIEW"
    school = _make_school(db_session, "b3g3")
    db_session.commit()
    headers = _super(client, db_session, "b3g3")
    response = _map(client, headers, draft.id, draft.board_course_id, schoolId=school.id)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "CHAPTER_NOT_PUBLISHED"


def test_a_super_admin_cannot_put_one_boards_chapter_on_another_boards_school(client, db_session):
    icse, icse_course = _cisce_chapter(db_session, "b3g4")
    cbse, _c = _make_chapter_with_skills(db_session, "B3G4")
    school = _make_school(db_session, "b3g4")  # CBSE
    db_session.commit()
    headers = _super(client, db_session, "b3g4")
    refused = _map(client, headers, icse.id, icse_course.id, schoolId=school.id)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["message"] == (
        f"That chapter is an ICSE chapter, and {school.name} follows CBSE. Choose a CBSE chapter for it."
    )
    assert _map(client, headers, cbse.id, cbse.board_course_id, schoolId=school.id).status_code == 200


def test_a_super_admin_may_still_map_for_a_school_with_no_board(client, db_session):
    """(guard) No board saved yet: nothing to check against."""
    icse, icse_course = _cisce_chapter(db_session, "b3g5")
    school = _make_school(db_session, "b3g5")
    school.board = None
    db_session.commit()
    headers = _super(client, db_session, "b3g5")
    assert _map(client, headers, icse.id, icse_course.id, schoolId=school.id).status_code == 200
