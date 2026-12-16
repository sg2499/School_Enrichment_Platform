"""Phase 5 close-out (16 Dec 2026): the last speed items from the Phase 5
re-audit (claude/PHASE5_REAUDIT_15DEC.md).

- R5-5: a long Hindi or Bengali school name was measured again on every
  child's page of a weekly PDF (the header's size and line split). It is
  now worked out once per build.
- NEW-P5-8: each download decoded the school's logo in full twice. The
  answer is kept per process, keyed by the bytes' hash.
- NEW-P5-9: publishing a chapter asked once per skill whether it had a
  ready bank question. It is now one grouped query.

Nothing a person sees changes: the guards pin the same PDF text, the same
logo handling and the same lessons published.
"""
import io

from pypdf import PdfReader
from sqlalchemy import event

from app.models import ConceptLesson, Question
from app.services import pdf_text, weekly_report_pdf
from tests.test_p4b5_scripts_and_uploads import _page
from tests.test_p5b2_chapter_counts import _chapter

HINDI_SCHOOL = "श्री सरस्वती विद्या मंदिर उच्चतर माध्यमिक विद्यालय एवं शिक्षा संस्थान नई दिल्ली"


# --- R5-5: the school name is laid out once per build --------------------------


def _name_measures(monkeypatch, children: int) -> int:
    """How many times one weekly PDF measures the school's name, or a part
    of it, in the header."""
    calls = []
    real = pdf_text.width

    def counting(text, font, size):
        if text and text in HINDI_SCHOOL:
            calls.append(text)
        return real(text, font, size)

    monkeypatch.setattr(pdf_text, "width", counting)
    weekly_report_pdf.render([_page(name=f"Child {i}", school=HINDI_SCHOOL) for i in range(children)])
    monkeypatch.setattr(pdf_text, "width", real)
    return len(calls)


def test_a_long_school_name_is_measured_once_per_pdf_not_once_per_child(monkeypatch):
    """Fails on 32adb78: ten children measured the name five times as often
    as two."""
    assert _name_measures(monkeypatch, 10) == _name_measures(monkeypatch, 2)


def test_the_header_reads_the_same_for_a_long_hindi_name():
    """(guard) Every child's sheet carries the same header lines, and
    nothing is carried from one build to the next."""
    pdf = weekly_report_pdf.render([_page(name=f"Child {i}", school=HINDI_SCHOOL) for i in range(3)])
    sheets = [page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages]
    first_line = sheets[0].splitlines()[0]
    assert all(sheet.splitlines()[0] == first_line for sheet in sheets)
    assert getattr(weekly_report_pdf, "_NAME_LAYOUT", {}) == {} and weekly_report_pdf._CLIPPED == {}
    english = weekly_report_pdf.render([_page(name="Asha Rao", school="Test School")])
    assert "Test School" in PdfReader(io.BytesIO(english)).pages[0].extract_text()


# --- NEW-P5-8: the logo is decoded once per process ----------------------------


def _download(raw: bytes) -> bytes:
    """What a weekly PDF download does with the stored logo: logo_bytes
    checks it (routes_weekly_reports.py), then render() checks it again."""
    from app.services import school_logo_service

    return weekly_report_pdf.render([_page(name="Asha Rao")], school_logo_service.readable_logo(raw))


def _decodes(monkeypatch) -> list:
    """Counts full decodes of a logo (readable_logo opens it with a fixed
    list of formats; ReportLab's own reads are not counted)."""
    from PIL import Image

    seen = []
    real = Image.open

    def counting(fp, *args, **kwargs):
        if kwargs.get("formats") is not None:
            seen.append(1)
        return real(fp, *args, **kwargs)

    monkeypatch.setattr(Image, "open", counting)
    return seen


def test_the_same_logo_is_decoded_once_not_twice_per_download(monkeypatch):
    """Fails on 32adb78: every download decoded the logo again, twice."""
    from app.services import school_logo_service
    from tests.test_school_logo import _png

    getattr(school_logo_service, "_READABLE", {}).clear()
    raw = _png(size=(320, 160))
    decodes = _decodes(monkeypatch)
    assert b"/Subtype /Image" in _download(raw)
    first = len(decodes)  # the stored logo, and its decoded form if it differs
    for _ in range(2):
        assert b"/Subtype /Image" in _download(raw)
    assert 1 <= first <= 2 and len(decodes) == first


def test_a_changed_or_damaged_logo_is_still_handled_as_before():
    """(guard) A new logo is drawn, not the old one from memory; a damaged
    one still gives a PDF without a logo (#202 review), however often."""
    from app.services import school_logo_service
    from tests.test_school_logo import _png

    getattr(school_logo_service, "_READABLE", {}).clear()
    first = _download(_png())
    second = _download(_png(size=(300, 300)))
    assert b"/Subtype /Image" in first and b"/Subtype /Image" in second
    assert school_logo_service.readable_logo(_png(size=(300, 300))) != school_logo_service.readable_logo(_png())
    for _ in range(2):
        broken = weekly_report_pdf.render([_page(name="Asha Rao")], b"not a picture")
        assert broken[:4] == b"%PDF" and b"/Subtype /Image" not in broken
        assert school_logo_service.readable_logo(b"not a picture") is None


def test_the_logo_memory_stays_small():
    """New: at most a few logos are kept, oldest out first."""
    from app.services import school_logo_service

    school_logo_service._READABLE.clear()
    for i in range(school_logo_service._READABLE_SIZE + 5):
        school_logo_service.readable_logo(f"not a picture {i}".encode())
    assert len(school_logo_service._READABLE) == school_logo_service._READABLE_SIZE


# --- NEW-P5-9: publishing asks once, not once per skill ------------------------


def _review_chapter(db, tag, no, skills):
    """A chapter in review whose skills (lessons in review) have the given
    bank questions: 'ready' (approved), 'draft', or 'generated' (approved
    but generated, never counted)."""
    chapter = _chapter(db, tag, status="REVIEW", no=no)
    for k, kind in enumerate(skills):
        lesson = ConceptLesson(chapter_id=chapter.id, code=f"P5C-{tag}-{k}", title=f"Skill {k}", sequence=k + 1, status="REVIEW")
        db.add(lesson)
        db.flush()
        status, origin = {"ready": ("APPROVED", "BANK"), "draft": ("DRAFT", "BANK"), "generated": ("APPROVED", "GENERATED")}[kind]
        db.add(
            Question(
                concept_lesson_id=lesson.id, code=f"P5C-{tag}-{k}-q", question_type="Numeric Entry",
                stem="1 + 1 = ?", correct_answer="2", status=status, origin=origin,
            )
        )
    db.commit()
    return chapter


def _queries(db, call):
    seen = []

    def count(conn, cursor, statement, *args):
        seen.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        result = call()
    finally:
        event.remove(engine, "before_cursor_execute", count)
    return result, len(seen)


def test_publishing_asks_the_same_number_of_queries_for_2_or_12_skills(db_session, monkeypatch):
    """Fails on 32adb78: one more query for every skill (NEW-P5-9). Making
    the practice sets is left out of the count: it is the same either way."""
    from app.api import routes_curriculum_admin as r

    monkeypatch.setattr(r, "generate_activities_for_chapter", lambda *a, **k: None)
    user = type("U", (), {"id": None})()  # only its id is read, by the step left out above
    small = _review_chapter(db_session, "R2", 996, ["ready"] * 2)
    big = _review_chapter(db_session, "R12", 997, ["ready"] * 12)
    for chapter in (small, big):  # loaded before counting, so neither count includes a reload
        db_session.refresh(chapter)
    (few_lessons, _), few = _queries(db_session, lambda: r._release_chapter_content(db_session, small, user))
    (many_lessons, _), many = _queries(db_session, lambda: r._release_chapter_content(db_session, big, user))
    assert (few_lessons, many_lessons) == (2, 12)
    assert many == few


def test_publishing_releases_exactly_the_skills_with_a_ready_bank_question(db_session, monkeypatch):
    """(guard) Same rule as before: a skill is published only if it has an
    approved bank question; draft-only and generated-only skills stay as
    they were."""
    from app.api import routes_curriculum_admin as r

    monkeypatch.setattr(r, "generate_activities_for_chapter", lambda *a, **k: None)
    chapter = _review_chapter(db_session, "RM", 998, ["ready", "draft", "generated", "ready"])
    lessons_published, _ = r._release_chapter_content(db_session, chapter, type("U", (), {"id": None})())
    db_session.commit()
    states = {
        lesson.code: lesson.status
        for lesson in db_session.query(ConceptLesson).filter(ConceptLesson.chapter_id == chapter.id)
    }
    assert lessons_published == 2
    assert states == {"P5C-RM-0": "PUBLISHED", "P5C-RM-1": "REVIEW", "P5C-RM-2": "REVIEW", "P5C-RM-3": "PUBLISHED"}
