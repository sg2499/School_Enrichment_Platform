"""R4 Chat C (11 Dec 2026).

- R4-5: a School Admin is never sent a skill's Draft or Published state, nor
  an edition Krama is still preparing (P4-D10). Every skill is still listed,
  as the Question Bank lists them, because practice draws approved questions
  from any skill of the chapter.
- NEW-P4B3-3: a calendar entry goes under the chapter's own subject and class.
- R4-6: a long Indic line is clipped by halving, and a weekly report build
  clips each repeated line once.
"""
import time

import pytest
from reportlab.pdfbase import pdfmetrics

from app.models import BoardCourse, ConceptLesson, CurriculumVersion, Question, SchoolCurriculumMap
from app.services import pdf_text, weekly_report_pdf
from tests.test_learning import (
    _get_or_create_board_course,
    _make_chapter_with_skills,
    _make_school,
    _make_school_admin,
    _make_super_admin,
)
from tests.test_school_scope_g6 import _as

# --- R4-5 -------------------------------------------------------------------------------------


def _chapter_with_a_draft_skill(db, sx):
    chapter, lessons = _make_chapter_with_skills(db, sx, n_skills=2)
    draft = ConceptLesson(chapter_id=chapter.id, code=f"S{sx}-03", title=f"Skill {sx}-3 Still Being Written", sequence=3,
                          status="DRAFT")
    db.add(draft)
    db.flush()
    for i, lesson in enumerate([*lessons, draft]):
        for status in ("APPROVED", "SME_REVIEW"):
            db.add(Question(concept_lesson_id=lesson.id, code=f"Q{sx}-{i}-{status[:2]}", origin="BANK", status=status,
                            question_type="Single Select", difficulty=1, stem=f"Question {i} {status}",
                            correct_answer="A"))
    db.commit()
    return chapter, draft


def test_a_school_admin_gets_every_skill_but_never_its_status(client, db_session):
    school = _make_school(db_session, "C5A")
    admin = _make_school_admin(db_session, school, "C5A")
    chapter, draft = _chapter_with_a_draft_skill(db_session, "C5A")

    headers = _as(client, admin.email)
    opened = client.get(f"/api/curriculum-admin/chapters/{chapter.id}", headers=headers)
    assert opened.status_code == 200, opened.text
    body = opened.json()
    skills = body["conceptLessons"]
    assert draft.id in {s["id"] for s in skills}, "every skill is listed, as in the Question Bank"
    for skill in skills:
        assert "status" not in skill, skill
        assert "review" not in skill, skill
    for review_word in ("DRAFT", "SME_REVIEW", "inReview", "flagged"):
        assert review_word not in opened.text, review_word

    listed = next(c for c in client.get("/api/curriculum-admin/chapters", headers=headers).json()["chapters"]
                  if c["id"] == chapter.id)
    bank = next(c for c in client.get("/api/overview/question-bank", headers=headers).json()["chapters"]
                if c["id"] == chapter.id)
    assert body["conceptLessonCount"] == listed["conceptLessonCount"] == len(skills) == bank["skillCount"] == 3
    assert body["questionCount"] == listed["questionCount"] == 3, "approved questions only, the same in both"


def test_the_super_admin_still_sees_each_skills_status(client, db_session):
    super_admin = _make_super_admin(db_session, "c5b")
    chapter, draft = _chapter_with_a_draft_skill(db_session, "C5B")
    headers = _as(client, super_admin.email)
    skills = client.get(f"/api/curriculum-admin/chapters/{chapter.id}", headers=headers).json()["conceptLessons"]
    assert {s["id"]: s["status"] for s in skills}[draft.id] == "DRAFT"
    assert all("review" in s for s in skills)


def test_a_school_admin_gets_published_editions_only_and_no_status(client, db_session):
    school = _make_school(db_session, "C5C")
    admin = _make_school_admin(db_session, school, "C5C")
    _course, _discipline, published = _get_or_create_board_course(db_session, "C5C")
    preparing = CurriculumVersion(board_id=published.board_id, code="CV-C5C-NEXT", label="Next Edition", status="DRAFT")
    db_session.add(preparing)
    db_session.commit()

    editions = client.get("/api/curriculum-admin/curriculum-versions", headers=_as(client, admin.email)).json()["curriculumVersions"]
    ids = {e["id"] for e in editions}
    assert published.id in ids and preparing.id not in ids
    assert all("status" not in e for e in editions)

    super_admin = _make_super_admin(db_session, "c5c")
    editions = client.get("/api/curriculum-admin/curriculum-versions", headers=_as(client, super_admin.email)).json()["curriculumVersions"]
    assert {e["id"]: e["status"] for e in editions}[preparing.id] == "DRAFT"


def test_new_paper_messages_say_what_is_ready_not_what_krama_approved():
    """NEW-P4B4-1: a teacher building a paper reads whether questions are
    ready, never Krama's word "approved" for its own review. A paper the
    teacher approves is the teacher's own step and keeps the word."""
    import ast
    import inspect

    from app.services import mock_paper_service

    tree = ast.parse(inspect.getsource(mock_paper_service))
    docstrings = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    said = [node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings]
    krama_review = [s for s in said if "approved question" in s.lower() or "approved questions" in s.lower()]
    assert krama_review == [], krama_review
    for sentence in ("None of these chapters has questions ready for papers yet.",
                     "No question is ready for this place yet.",
                     "No other question is ready for this place. Try new numbers instead.",
                     "No question is ready for this place."):
        assert sentence in said, sentence


# --- NEW-P4B3-3 -------------------------------------------------------------------------------

WRONG_SUBJECT = "That chapter belongs to another subject or class. Choose it under its own subject."


@pytest.mark.parametrize("role", ["ADMIN", "SUPER_ADMIN"])
def test_a_chapter_goes_on_the_calendar_only_under_its_own_subject(client, db_session, role):
    sx = f"C3{role[0]}"
    school = _make_school(db_session, sx)
    chapter, _lessons = _make_chapter_with_skills(db_session, sx)
    own = db_session.get(BoardCourse, chapter.board_course_id)
    other = BoardCourse(board_id=own.board_id, class_level_id=own.class_level_id, code=f"MATH2-{sx}",
                        display_name="Mathematics (Other)", status="PUBLISHED")
    db_session.add(other)
    db_session.commit()
    who = _make_school_admin(db_session, school, sx) if role == "ADMIN" else _make_super_admin(db_session, sx.lower())
    headers = _as(client, who.email)
    body = {"schoolId": school.id, "chapterId": chapter.id}

    refused = client.post("/api/curriculum-admin/school-curriculum-maps", json={**body, "boardCourseId": other.id}, headers=headers)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["message"] == WRONG_SUBJECT
    db_session.expire_all()
    assert db_session.query(SchoolCurriculumMap).filter(SchoolCurriculumMap.school_id == school.id).count() == 0

    added = client.post("/api/curriculum-admin/school-curriculum-maps", json={**body, "boardCourseId": own.id}, headers=headers)
    assert added.status_code in (200, 201), added.text


# --- R4-6 -------------------------------------------------------------------------------------

HINDI_NAMES = [
    "केंद्रीय विद्यालय संगठन क्षेत्रीय कार्यालय, नई दिल्ली",
    "श्री गुरु हरकृष्ण पब्लिक स्कूल, वसंत विहार",
    "राजकीय प्रतिभा विकास विद्यालय, सूरजमल विहार, दिल्ली",
]
BENGALI_NAMES = [
    "পশ্চিমবঙ্গ আদর্শ বিদ্যালয়, কলকাতা",
    "রামকৃষ্ণ মিশন বিদ্যাপীঠ, পুরুলিয়া",
]


def _old_clip(text, font, size, room):
    """clip as it was before R4-6, for comparison."""
    text = str(text or "")
    if pdf_text.width(text, font, size) <= room:
        return text
    parts = pdf_text.clusters(text)
    while parts and pdf_text.width("".join(parts) + "…", font, size) > room:
        parts.pop()
    return "".join(parts).rstrip() + "…"


def _fonts():
    weekly_report_pdf._register_fonts()
    return weekly_report_pdf.SERIF


def test_clipping_a_long_indic_line_gives_the_same_cut_as_before(monkeypatch):
    font = _fonts()
    for name in HINDI_NAMES + BENGALI_NAMES:
        for room in (40, 90, 150, 240, 400):
            assert pdf_text.clip(name, font, 16, room) == _old_clip(name, font, 16, room), (name, room)


def test_clipping_a_long_indic_line_measures_it_a_few_times_only(monkeypatch):
    font = _fonts()
    longest = ("राजकीय प्रतिभा विकास विद्यालय " * 9)[:255]
    calls = []
    real = pdf_text.width
    monkeypatch.setattr(pdf_text, "width", lambda *a: calls.append(1) or real(*a))
    clipped = pdf_text.clip(longest, font, 16, 300)
    assert clipped.endswith("…") and real(clipped, font, 16) <= 300
    assert len(calls) <= 12, f"{len(calls)} measures for one line"


def test_plain_english_is_clipped_as_before():
    for text in ("Krama Demo School, Kolkata", "A" * 200, "St. Xavier's Collegiate School " * 4):
        for room in (30, 80, 160):
            expected = text
            if pdfmetrics.stringWidth(text, "Helvetica", 12) > room:
                expected = text
                while expected and pdfmetrics.stringWidth(expected + "…", "Helvetica", 12) > room:
                    expected = expected[:-1]
                expected = expected.rstrip() + "…"
            assert pdf_text.clip(text, "Helvetica", 12, room) == expected


def test_a_weekly_report_build_clips_the_school_name_once(monkeypatch):
    from tests.test_p4b5_scripts_and_uploads import _page

    school = ("राजकीय प्रतिभा विकास विद्यालय, सूरजमल विहार " * 4)[:150]
    pages = [_page(name=f"विद्यार्थी {i}", school=school) for i in range(12)]
    counted = []
    real = pdf_text.clip
    monkeypatch.setattr(pdf_text, "clip", lambda text, *a: counted.append(text) or real(text, *a))

    started = time.perf_counter()
    pdf = weekly_report_pdf.render(pages)
    took = time.perf_counter() - started
    assert pdf[:4] == b"%PDF"
    header_clips = [t for t in counted if t and t in school]
    assert header_clips, "the school name is clipped"
    assert len(header_clips) == len(set(header_clips)), "each header line is clipped once per build"
    assert weekly_report_pdf._CLIPPED == {}, "nothing is kept after the build"
    assert took < 30
