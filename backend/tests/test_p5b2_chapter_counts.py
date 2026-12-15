"""Phase 5 Batch 2 (14 Dec 2026): Curriculum Studio's chapter counts in a
fixed number of queries.

The chapter list asked the database twice per chapter (its skills, then its
bank questions): 129 queries for production's 60 chapters. A chapter's page
asked once per skill, and so did the check that runs before publishing
(NEW-P5-7). Each is now one grouped query.

What each person sees must not change, so the guards give every chapter and
every skill a different count: a grouping keyed on the wrong column cannot
pass them. A school's admin still counts approved questions only (A-051,
P4-D10), still sees only published chapters of a published edition on its
own board (A-034), and a skill whose only ready question was generated still
blocks publishing (A-001's gate counts bank questions only).
"""
from sqlalchemy import event

from app.models import Board, BoardCourse, Chapter, ClassLevel, ConceptLesson, CurriculumVersion, Question
from tests.test_curriculum_admin import (
    _get_or_create_board_course,
    _login,
    _make_school_admin,
    _make_super_admin,
)

SA = {"x-auth-role": "SUPER_ADMIN"}
AD = {"x-auth-role": "ADMIN"}


def _statements(db, call):
    seen = []

    def count(conn, cursor, statement, *args):
        seen.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        response = call()
    finally:
        event.remove(engine, "before_cursor_execute", count)
    return response, len(seen)


def _chapter(db, tag, *, status="PUBLISHED", board_course=None, version=None, no=900):
    bc, discipline, cv = _get_or_create_board_course(db)
    chapter = Chapter(
        discipline_id=discipline.id,
        board_course_id=(board_course or bc).id,
        curriculum_version_id=(version or cv).id,
        code=f"P5B2-{tag}",
        chapter_no=no,
        title=f"Counts {tag}",
        status=status,
    )
    db.add(chapter)
    db.flush()
    return chapter


def _skill(db, chapter, tag, *, approved=0, draft=0, generated=0, seq=1):
    """A skill with the given bank questions (approved / draft) and
    generated ones (approved, origin GENERATED: never counted)."""
    lesson = ConceptLesson(chapter_id=chapter.id, code=f"P5B2-{tag}", title=f"Skill {tag}", sequence=seq, status="PUBLISHED")
    db.add(lesson)
    db.flush()
    n = 0
    for status, how_many, origin in (("APPROVED", approved, "BANK"), ("DRAFT", draft, "BANK"), ("APPROVED", generated, "GENERATED")):
        for _ in range(how_many):
            n += 1
            db.add(
                Question(
                    concept_lesson_id=lesson.id,
                    code=f"P5B2-{tag}-{n}",
                    question_type="Numeric Entry",
                    stem="1 + 1 = ?",
                    correct_answer="2",
                    status=status,
                    origin=origin,
                )
            )
    db.flush()
    return lesson


def _world(db, p):
    """Chapters whose every count differs, as (lessons, all bank, approved bank):
    A 3 skills (2+0, 1+3, 0+1 with 4 generated) -> 3, 7, 3
    B 1 skill  (5+2)                            -> 1, 7, 5
    C no skills                                 -> 0, 0, 0
    D 2 skills, nothing approved (0+4, 0+2)     -> 2, 6, 0
    E 4 skills (1+0 each)                       -> 4, 4, 4
    plus a Draft chapter, one in a Draft edition, and one on another board,
    which a school's admin must not see at all."""
    a = _chapter(db, p + "A", no=901)
    _skill(db, a, p + "A1", approved=2, seq=1)
    _skill(db, a, p + "A2", approved=1, draft=3, seq=2)
    _skill(db, a, p + "A3", draft=1, generated=4, seq=3)
    b = _chapter(db, p + "B", no=902)
    _skill(db, b, p + "B1", approved=5, draft=2)
    c = _chapter(db, p + "C", no=903)
    d = _chapter(db, p + "D", no=904)
    _skill(db, d, p + "D1", draft=4, seq=1)
    _skill(db, d, p + "D2", draft=2, seq=2)
    e = _chapter(db, p + "E", no=905)
    for i in range(4):
        _skill(db, e, f"{p}E{i}", approved=1, seq=i + 1)
    hidden_draft = _chapter(db, p + "HD", status="DRAFT", no=906)
    _skill(db, hidden_draft, p + "HD1", approved=3)
    bc, _discipline, cv = _get_or_create_board_course(db)
    draft_edition = CurriculumVersion(board_id=bc.board_id, code=f"2027-{p}", label="2027-28", status="DRAFT", effective_from="2027-04-01")
    db.add(draft_edition)
    db.flush()
    next_year = _chapter(db, p + "NY", version=draft_edition, no=907)
    _skill(db, next_year, p + "NY1", approved=2)
    other_board = Board(code=f"P5B2{p}", display_name="Other Board")
    db.add(other_board)
    db.flush()
    level = db.query(ClassLevel).filter(ClassLevel.code == "5").one()
    other_course = BoardCourse(board_id=other_board.id, class_level_id=level.id, code="MATHEMATICS", display_name="Mathematics", status="PUBLISHED")
    other_cv = CurriculumVersion(board_id=other_board.id, code="2026-27", label="2026-27", status="PUBLISHED", effective_from="2026-04-01")
    db.add_all([other_course, other_cv])
    db.flush()
    icse = _chapter(db, p + "IC", board_course=other_course, version=other_cv, no=908)
    _skill(db, icse, p + "IC1", approved=6)
    db.commit()
    return {"A": a, "B": b, "C": c, "D": d, "E": e, "HD": hidden_draft, "NY": next_year, "IC": icse}


def _by_code(body, p):
    pre = f"P5B2-{p}"
    return {c["code"].removeprefix(pre): (c["conceptLessonCount"], c["questionCount"]) for c in body["chapters"] if c["code"].startswith(pre)}


def test_the_super_admin_list_counts_every_chapter_exactly(client, db_session):
    """(guard) Lessons and bank questions per chapter, any status."""
    _world(db_session, "W1")
    _make_super_admin(db_session, "p5b2-sa@example.com")
    h = {**_login(client, "p5b2-sa@example.com"), **SA}
    body = client.get("/api/curriculum-admin/chapters", headers=h).json()
    assert _by_code(body, "W1") == {
        "A": (3, 7), "B": (1, 7), "C": (0, 0), "D": (2, 6), "E": (4, 4),
        "HD": (1, 3), "NY": (1, 2), "IC": (1, 6),
    }
    approved = {c["code"].removeprefix("P5B2-W1"): c["approvedQuestionCount"] for c in body["chapters"] if c["code"].startswith("P5B2-W1")}
    assert approved == {"A": 3, "B": 5, "C": 0, "D": 0, "E": 4, "HD": 3, "NY": 2, "IC": 6}


def test_a_school_admin_counts_approved_questions_on_its_own_published_chapters(client, db_session):
    """(guard) Approved questions only; no Draft chapter, no chapter of a
    Draft edition, no chapter of another board."""
    _world(db_session, "W2")
    _make_school_admin(db_session, "p5b2-ad@example.com", "P5B2 School")
    h = {**_login(client, "p5b2-ad@example.com"), **AD}
    body = client.get("/api/curriculum-admin/chapters", headers=h).json()
    assert _by_code(body, "W2") == {"A": (3, 3), "B": (1, 5), "C": (0, 0), "D": (2, 0), "E": (4, 4)}
    assert all("approvedQuestionCount" not in c for c in body["chapters"])


def test_the_filters_still_narrow_the_list(client, db_session):
    """(guard) board_id, class_level_id and discipline_id, with the counts."""
    w = _world(db_session, "W3")
    _make_super_admin(db_session, "p5b2-sf@example.com")
    h = {**_login(client, "p5b2-sf@example.com"), **SA}
    icse = w["IC"]
    course = db_session.get(BoardCourse, icse.board_course_id)
    params = {"board_id": course.board_id, "class_level_id": course.class_level_id, "discipline_id": icse.discipline_id}
    body = client.get("/api/curriculum-admin/chapters", params=params, headers=h).json()
    assert _by_code(body, "W3") == {"IC": (1, 6)}
    cbse = db_session.get(BoardCourse, w["A"].board_course_id)
    body = client.get("/api/curriculum-admin/chapters", params={"board_id": cbse.board_id}, headers=h).json()
    assert set(_by_code(body, "W3")) == {"A", "B", "C", "D", "E", "HD", "NY"}


def test_a_chapters_page_counts_each_skill_exactly(client, db_session):
    """(guard) Per skill, for both roles."""
    w = _world(db_session, "W4")
    _make_super_admin(db_session, "p5b2-sd@example.com")
    h = {**_login(client, "p5b2-sd@example.com"), **SA}
    body = client.get(f"/api/curriculum-admin/chapters/{w['A'].id}", headers=h).json()
    assert [(s["code"], s["questionCount"]) for s in body["conceptLessons"]] == [("P5B2-W4A1", 2), ("P5B2-W4A2", 4), ("P5B2-W4A3", 1)]
    assert (body["conceptLessonCount"], body["questionCount"]) == (3, 7)
    client.cookies.clear()
    _make_school_admin(db_session, "p5b2-ad2@example.com", "P5B2 School 2")
    h = {**_login(client, "p5b2-ad2@example.com"), **AD}
    body = client.get(f"/api/curriculum-admin/chapters/{w['A'].id}", headers=h).json()
    assert [(s["code"], s["questionCount"]) for s in body["conceptLessons"]] == [("P5B2-W4A1", 2), ("P5B2-W4A2", 1), ("P5B2-W4A3", 0)]
    assert (body["conceptLessonCount"], body["questionCount"]) == (3, 3)
    empty = client.get(f"/api/curriculum-admin/chapters/{w['C'].id}", headers=h).json()
    assert (empty["conceptLessons"], empty["conceptLessonCount"], empty["questionCount"]) == ([], 0, 0)


def _add_chapters(db, tag, n, skills=1):
    for i in range(n):
        ch = _chapter(db, f"{tag}{i}", no=950 + i)
        for k in range(skills):
            _skill(db, ch, f"{tag}{i}-{k}", approved=1, draft=1, seq=k + 1)
    db.commit()


def test_the_list_asks_the_same_number_of_queries_for_3_or_30_chapters(client, db_session):
    """Fails on 896f5ae: two more queries for every chapter. Each role has
    its own client, signed in once (a two-factor code works once), and a
    first request is made before counting (it runs one-off session work)."""
    from fastapi.testclient import TestClient

    from app.main import app

    _make_super_admin(db_session, "p5b2-sq@example.com")
    _make_school_admin(db_session, "p5b2-aq@example.com", "P5B2 School Q")
    _add_chapters(db_session, "Q3-", 3)
    with TestClient(app) as other:
        signed_in = [
            (client, {**_login(client, "p5b2-sq@example.com"), **SA}),
            (other, {**_login(other, "p5b2-aq@example.com"), **AD}),
        ]
        few = []
        for c, h in signed_in:
            c.get("/api/curriculum-admin/chapters", headers=h)
            _r, n = _statements(db_session, lambda: c.get("/api/curriculum-admin/chapters", headers=h))
            few.append(n)
        _add_chapters(db_session, "Q30-", 27)
        for (c, h), n_few in zip(signed_in, few):
            response, n_many = _statements(db_session, lambda: c.get("/api/curriculum-admin/chapters", headers=h))
            assert response.status_code == 200 and len(response.json()["chapters"]) >= 30
            assert n_many == n_few, h["x-auth-role"]


def test_a_chapters_page_asks_the_same_number_of_queries_for_2_or_12_skills(client, db_session):
    """Fails on 896f5ae: one more query for every skill."""
    _make_super_admin(db_session, "p5b2-sk@example.com")
    small = _chapter(db_session, "S2", no=980)
    big = _chapter(db_session, "S12", no=981)
    for k in range(2):
        _skill(db_session, small, f"S2-{k}", approved=1, seq=k + 1)
    for k in range(12):
        _skill(db_session, big, f"S12-{k}", approved=1, seq=k + 1)
    db_session.commit()
    h = {**_login(client, "p5b2-sk@example.com"), **SA}
    for ch in (small, big):  # first loads after the commit, not counted
        client.get(f"/api/curriculum-admin/chapters/{ch.id}", headers=h)
    _r, few = _statements(db_session, lambda: client.get(f"/api/curriculum-admin/chapters/{small.id}", headers=h))
    _r, many = _statements(db_session, lambda: client.get(f"/api/curriculum-admin/chapters/{big.id}", headers=h))
    assert many == few


def test_publishing_still_needs_an_approved_bank_question_in_every_skill(client, db_session):
    """(guard) The gate before publishing: a skill whose only ready
    question is generated, or whose bank questions are all Draft, blocks it
    and is named; a chapter where every skill has one publishes."""
    from app.api import routes_curriculum_admin as r

    blocked = _chapter(db_session, "PB", status="REVIEW", no=990)
    _skill(db_session, blocked, "PB1", approved=1, seq=1)
    _skill(db_session, blocked, "PB2", draft=3, generated=2, seq=2)
    _skill(db_session, blocked, "PB3", draft=1, seq=3)
    ok = _chapter(db_session, "PO", status="REVIEW", no=991)
    _skill(db_session, ok, "PO1", approved=1, seq=1)
    _skill(db_session, ok, "PO2", approved=2, draft=1, seq=2)
    empty = _chapter(db_session, "PE", status="REVIEW", no=992)
    db_session.commit()
    reason = r._chapter_publish_blocker(db_session, blocked)
    assert reason["details"] == {"conceptLessonsMissingQuestions": ["P5B2-PB2", "P5B2-PB3"]}
    assert r._chapter_publish_blocker(db_session, ok) is None
    assert "no concept lessons" in r._chapter_publish_blocker(db_session, empty)["message"]


def test_the_publish_check_asks_the_same_number_of_queries_for_2_or_12_skills(db_session):
    """Fails on 896f5ae: one more query for every skill (NEW-P5-7)."""
    from app.api import routes_curriculum_admin as r

    small = _chapter(db_session, "PS2", status="REVIEW", no=993)
    big = _chapter(db_session, "PS12", status="REVIEW", no=994)
    for k in range(2):
        _skill(db_session, small, f"PS2-{k}", approved=1, seq=k + 1)
    for k in range(12):
        _skill(db_session, big, f"PS12-{k}", approved=1, seq=k + 1)
    db_session.commit()
    _r, few = _statements(db_session, lambda: r._chapter_publish_blocker(db_session, small))
    _r, many = _statements(db_session, lambda: r._chapter_publish_blocker(db_session, big))
    assert many == few


def test_a_status_change_answers_with_the_chapters_counts(client, db_session):
    """(guard) The Super Admin's status change returns the chapter's summary
    through the one-chapter caller: every bank question, any status."""
    ch = _chapter(db_session, "ST", status="DRAFT", no=995)
    _skill(db_session, ch, "ST1", approved=3, draft=1, seq=1)
    _skill(db_session, ch, "ST2", draft=2, generated=5, seq=2)
    db_session.commit()
    _make_super_admin(db_session, "p5b2-st@example.com")
    h = {**_login(client, "p5b2-st@example.com"), **SA}
    r = client.patch(f"/api/curriculum-admin/chapters/{ch.id}/status", json={"status": "REVIEW"}, headers=h)
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["conceptLessonCount"], r.json()["questionCount"]) == ("REVIEW", 2, 6)
