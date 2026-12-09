"""Phase 4 Batch 5 (9 Dec 2026).

A-033: a name, school, note or remark typed in Hindi (Devanagari) or Bengali
prints properly on the report card and the weekly report, shaped as a
browser shapes it, instead of as boxes. English PDFs are unchanged byte for
byte.

NEW-A024-1: the upload size gate's 413 reaches the browser with the CORS and
security headers, so the page can show the sentence.
"""
from __future__ import annotations

import random
from xml.sax.saxutils import escape

import pytest
from reportlab import rl_config
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.platypus import Paragraph

from app.services import report_card_pdf, weekly_report_pdf

HINDI_NAME = "प्रिया शर्मा"
BENGALI_NAME = "শ্রেয়া রায়চৌধুরী"


def _bands():
    return [{"label": "A1", "minPercent": "91"}, {"label": "B1", "minPercent": "0"}]


def _card(name="Asha Rao", school="Test School", remark=None, subject="Mathematics"):
    return {
        "cardTerm": "TERM_1", "title": "Term 1 Report Card", "year": "2026-27",
        "school": {"name": school, "city": "Pune"},
        "student": {"name": name, "code": "C1", "classLevel": "Class 5", "section": "A", "dob": None},
        "subjects": [{
            "subject": subject, "components": [{"name": "Written", "maxMarks": 80, "status": "MARKS", "marks": "71"}],
            "result": "88.8", "grade": "B1", "outcomeLabel": "Pass", "gradeBands": _bands(), "notes": [],
        }],
        "coScholastic": {"areas": ["Art Education"], "grades": {"TERM_1": {"Art Education": "A"}}, "scale": [{"label": "A", "meaning": "Outstanding"}]},
        "attendance": {"TERM_1": {"daysPresent": 98, "workingDays": 104}},
        "remark": remark, "issuedAt": "2026-10-26T06:00:00+00:00",
    }


def _page(name="Asha Rao", school="Test School", note=None, issued_by="Neha Banerjee", sets=1,
          city="Pune", set_title="Fractions", subject="Mathematics", skill="Comparing fractions", paper="Half-Yearly Practice"):
    one = {"title": set_title, "subject": subject, "chapterNo": 4, "dueDate": "2026-12-03",
           "status": "DONE_ON_TIME", "statusLabel": "Done on Time", "score": 9, "possible": 10}
    return {
        "title": "Weekly Practice Report", "school": {"name": school, "city": city},
        "student": {"id": "s", "name": name, "code": "C1", "classLevel": "Class 5", "section": "A"},
        "week": {"start": "2026-11-30", "end": "2026-12-06", "label": "30 Nov to 6 Dec 2026"},
        "sets": [one] * sets, "totals": {"given": sets, "done": sets, "onTime": sets, "late": 0, "notDone": 0, "open": 0},
        "weekNumbers": {"answered": 12, "marked": 10, "percent": 90, "ownPractice": 0},
        "mockPapers": [{"title": paper, "handedInAt": "2026-12-04T10:00:00+00:00", "score": 34, "maxScore": 40, "percent": 85.0, "waiting": False}],
        "skills": {"strong": [{"title": skill, "chapterNo": 4, "percent": 92}], "workOn": [{"title": skill, "chapterNo": 5, "percent": 55}]},
        "notes": {"section": "Test on Friday.", "child": note},
        "issuedAt": "2026-12-07T06:00:00+00:00", "issuedBy": issued_by,
    }


# --- the fonts ship, and shaping is switched on -----------------------------------------


def test_the_shaping_library_and_fonts_ship_with_the_app():
    """If uharfbuzz or a Noto file went missing, Hindi and Bengali would
    quietly print as boxes again; CI catches it here instead."""
    import uharfbuzz  # noqa: F401

    from app.services import pdf_text

    assert pdf_text.available()
    for family in ("Devanagari", "Bengali"):
        for face in ("Sans{f}-Regular", "Sans{f}-SemiBold", "Sans{f}-Bold", "Serif{f}-Regular", "Serif{f}-SemiBold"):
            assert (pdf_text._FONTS / f"Noto{face.format(f=family)}.ttf").is_file()
        assert (pdf_text._FONTS / f"OFL-Noto{family}.txt").is_file()


# --- both PDFs carry the scripts --------------------------------------------------------


def test_report_card_prints_hindi_and_bengali_in_noto():
    pdf = report_card_pdf.render([_card(name=HINDI_NAME, school="श्री सरस्वती विद्या मंदिर", subject="हिंदी",
                                        remark="बहुत अच्छा काम। শ্রেয়া-র মতো অনুশীলন করো।")])
    assert pdf[:4] == b"%PDF"
    assert b"NotoSansDevanagari" in pdf and b"NotoSansBengali" in pdf


def test_weekly_report_prints_hindi_and_bengali_in_noto():
    # Bengali in the band (school), the details (name), the teacher's note,
    # the footer (issuer) and, on a second sheet, the "continued" line.
    pdf = weekly_report_pdf.render([_page(name=BENGALI_NAME, school="পশ্চিমবঙ্গ আদর্শ বিদ্যালয়", note="খুব ভালো কাজ করেছ ।",
                                          issued_by="অনিতা বন্দ্যোপাধ্যায়", sets=16, city="কলকাতা", set_title="ভগ্নাংশের যোগ",
                                          subject="গণিত", skill="ভগ্নাংশের তুলনা", paper="অর্ধবার্ষিক অনুশীলন পত্র"),
                                    _page(name=HINDI_NAME, note="शाबाश!", skill="दशमलव को भिन्न में बदलना")])
    assert pdf[:4] == b"%PDF"
    assert b"NotoSerifBengali" in pdf and b"NotoSansBengali" in pdf and b"NotoSansDevanagari" in pdf


# --- shaped exactly as HarfBuzz shapes the script -----------------------------------------


def _hb_glyphs(font_name: str, text: str, script: str) -> list[int]:
    import uharfbuzz as hb

    font = pdfmetrics.getFont(font_name)
    hbf = hb.Font(hb.Face(hb.Blob(font.face._ttf_data)))
    buf = hb.Buffer()
    buf.add_str(text)
    buf.script = script.lower()
    buf.direction = "ltr"
    hb.shape(hbf, buf, {"kern": True, "liga": True, "dlig": True})
    return [info.codepoint for info in buf.glyph_infos]


def _drawn_words(paragraph: Paragraph) -> list[tuple[str, list[int]]]:
    """(font, glyph ids) for each word ReportLab will draw. A shaped glyph
    with no character of its own is mapped to a private one in the font's
    table, so the table gives every glyph id back."""
    paragraph.wrap(10_000, 10_000)
    out = []
    for frag in paragraph.blPara.lines[0].words:
        if not frag.fontName.startswith("IN-"):
            continue  # an English word, in a font that is not shaped
        face = pdfmetrics.getFont(frag.fontName).face
        for word in frag.text.split(" "):
            if word:
                out.append((frag.fontName, [face.charToGlyph[ord(ch)] for ch in word]))
    return out


@pytest.mark.parametrize(
    "text, words",
    [
        ("प्रिया", [("Deva", "प्रिया")]),
        ("क्षत्रिय श्रीवास्तव", [("Deva", "क्षत्रिय"), ("Deva", "श्रीवास्तव")]),
        ("(प्रिया) 1.प्रिया हिंदी।", [("Deva", "(प्रिया)"), ("Deva", "1.प्रिया"), ("Deva", "हिंदी।")]),
        # A word that starts with an English letter is split, or ReportLab
        # would shape the Hindi part as English (the vowel sign out of place).
        ("Mr.शर्मा", [("Deva", "शर्मा")]),
        ("Priya/प्रिया", [("Deva", "प्रिया")]),
        ("A-প্রিয়া", [("Beng", "প্রিয়া")]),
        ("শ্রেয়া রায়চৌধুরী আজ।", [("Beng", "শ্রেয়া"), ("Beng", "রায়চৌধুরী"), ("Beng", "আজ।")]),
        # A danda typed after a space takes the script of the words around it:
        # the Latin faces have none, so it would print as a box.
        ("बहुत अच्छा ।", [("Deva", "बहुत"), ("Deva", "अच्छा"), ("Deva", "।")]),
        ("খুব ভালো ।", [("Beng", "খুব"), ("Beng", "ভালো"), ("Beng", "।")]),
        ("Good work ।", [("Deva", "।")]),
    ],
)
def test_each_word_is_shaped_as_its_own_script(text, words):
    from app.services import pdf_text

    assert pdf_text.available()
    drawn = _drawn_words(pdf_text.paragraph(text, ParagraphStyle("t", fontName="Helvetica", fontSize=10)))
    assert len(drawn) == len(words)
    for (font, glyphs), (script, word) in zip(drawn, words):
        assert font == f"IN-{script}-sans"
        assert glyphs == _hb_glyphs(font, word, script)


def test_a_word_never_mixes_two_scripts():
    from app.services import pdf_text

    assert pdf_text.words("Mr.शर्मा") == [("Latn", "Mr."), ("Deva", "शर्मा")]
    assert pdf_text.words("प्रियাদাস") == [("Deva", "प्रिय"), ("Beng", "াদাস")]
    assert pdf_text.words("(প্রিয়া)") == [("Beng", "(প্রিয়া)")]
    # Punctuation on its own follows the letters next to it; only a danda
    # looks further for a Hindi or Bengali word.
    assert pdf_text._markup("प्रिया (Priya) .", "Helvetica")[0].endswith('<font name="Helvetica">.</font>')
    assert pdf_text._markup("Asha ।", "Helvetica")[0].endswith('<font name="IN-Deva-sans">।</font>')


def test_a_cut_name_never_ends_mid_letter():
    from app.services import pdf_text

    assert pdf_text.cut("श्रीवास्तव", 5) == "श्री…"  # 4 characters, one letter
    assert pdf_text.cut("श्रीवास्तव", 6) == "श्री…"  # वा does not fit whole, so it is left out
    assert pdf_text.first_letter("प्रिया") == "प्रि"
    assert pdf_text.cut("Asha Rao", 40) == "Asha Rao"
    assert pdf_text.cut("Abcdefgh", 5) == "Abcd…"


# --- English is untouched ---------------------------------------------------------------


def test_english_pdfs_are_byte_identical_to_the_old_path(monkeypatch):
    """Built twice in this run with fixed PDF ids and dates: once through
    pdf_text, once with pdf_text swapped for the code it replaced."""
    from app.services import pdf_text

    cards = [_card(remark="Asha reads well; keep it up — ₹ 50 prize, Rōhan's 92%.")]
    pages = [_page(note="Good work, Asha!", sets=16), _page(name="A Very Long Student Name That Has To Wrap Somewhere Sensible")]
    monkeypatch.setattr(rl_config, "invariant", 1)
    new = (report_card_pdf.render(cards), weekly_report_pdf.render(pages))
    # Invariant mode is really on: a second build is the same to the byte, so
    # the comparison below cannot pass merely by landing in the same second.
    assert report_card_pdf.render(cards) == new[0] and b"/CreationDate (D:20000101000000" in new[0]

    def old_clip(text, font, size, width):
        if pdfmetrics.stringWidth(text, font, size) <= width:
            return text
        while text and pdfmetrics.stringWidth(text + "…", font, size) > width:
            text = text[:-1]
        return text.rstrip() + "…"

    def old_draw(c, x, y, text, *, align="left"):
        {"left": c.drawString, "right": c.drawRightString, "center": c.drawCentredString}[align](x, y, text)

    monkeypatch.setattr(pdf_text, "paragraph", lambda text, style: Paragraph(escape(str(text if text is not None else "")), style))
    monkeypatch.setattr(pdf_text, "width", lambda text, font, size: pdfmetrics.stringWidth(text, font, size))
    monkeypatch.setattr(pdf_text, "clip", old_clip)
    monkeypatch.setattr(pdf_text, "draw", old_draw)
    monkeypatch.setattr(pdf_text, "cut", lambda text, limit: (lambda t: t if len(t) <= limit else t[: limit - 1].rstrip() + "…")(str(text or "")))
    monkeypatch.setattr(pdf_text, "first_letter", lambda word: word[0].upper())
    old = (report_card_pdf.render(cards), weekly_report_pdf.render(pages))
    assert new[0] == old[0]
    assert new[1] == old[1]
    assert b"Noto" not in new[0] + new[1]


# --- no text can stop a PDF -------------------------------------------------------------


def test_no_mix_of_scripts_fails_a_pdf():
    pools = [range(0x20, 0x7F), range(0xA0, 0x250), range(0x900, 0x980), range(0x980, 0xA00), range(0x2000, 0x2070),
             range(0x1F300, 0x1F650), range(0x4E00, 0x4E40), range(0x300, 0x370), [0x200B, 0x200C, 0x200D, 0xFEFF, 0x25CC],
             range(0xA8E0, 0xA900), range(0x1CD0, 0x1D00), range(0x600, 0x6FF)]
    rng = random.Random(20261209)

    def text():
        return "".join(" " if rng.random() < 0.15 else chr(rng.choice(rng.choice(pools))) for _ in range(rng.randint(1, 30)))

    for _ in range(12):
        cards = [_card(name=text(), school=text(), remark=text(), subject=text()) for _ in range(5)]
        assert report_card_pdf.render(cards)[:4] == b"%PDF"
        pages = [_page(name=text(), school=text(), note=text(), issued_by=text(), city=text(), set_title=text(),
                       subject=text(), skill=text(), paper=text()) for _ in range(5)]
        assert weekly_report_pdf.render(pages)[:4] == b"%PDF"


def test_without_the_fonts_a_pdf_is_still_made(monkeypatch):
    """A missing font file or shaping library prints Hindi as boxes, as it
    did before, but never fails the PDF."""
    from app.services import pdf_text

    monkeypatch.setattr(pdf_text, "_ready", False)
    assert report_card_pdf.render([_card(name=HINDI_NAME, remark="बहुत अच्छा।")])[:4] == b"%PDF"
    pdf = weekly_report_pdf.render([_page(name=BENGALI_NAME, school="পশ্চিমবঙ্গ আদর্শ বিদ্যালয়", note="খুব ভালো।")])
    assert pdf[:4] == b"%PDF" and b"Noto" not in pdf


def test_pdfs_built_at_the_same_time_print_the_same_letters(monkeypatch):
    """The PDF routes run on a thread pool, and ReportLab gives shaped glyphs
    private codes in the shared font as it meets them, check-then-take.
    Without pdf_text.RENDER_LOCK, PDFs built at once crash or swap letters;
    with it, each matches the one built alone. Thread switches are forced
    often so the race shows."""
    import sys
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(rl_config, "invariant", 1)
    consonants = [chr(c) for c in range(0x915, 0x939)]
    signs = ["", "\u093e", "\u093f", "\u0940", "\u0941", "\u0947", "\u094b", "\u0902", "\u0943"]

    def name(seed):
        r = random.Random(seed)
        return " ".join(r.choice(consonants) + "\u094d" + r.choice(consonants) + "\u094d" + r.choice(consonants) + r.choice(signs)
                        for _ in range(12))

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for round_ in range(3):
            jobs = [[_card(name=name(1000 * round_ + i), remark=name(1000 * round_ + i + 500))] for i in range(24)]
            with ThreadPoolExecutor(max_workers=12) as pool:
                together = list(pool.map(report_card_pdf.render, jobs))
            assert together == [report_card_pdf.render(job) for job in jobs]
    finally:
        sys.setswitchinterval(interval)


# --- NEW-A024-1: the 413 reaches the page ---------------------------------------------


@pytest.mark.parametrize(
    "path",
    ["/api/school-settings/logo", "/api/learning/attempts/a1/answers/q1/attachment", "/api/my-papers/p1/answers/q1/attachment"],
)
def test_an_oversized_upload_is_refused_with_cors_and_security_headers(client, path):
    from app.main import _cors_origins

    origin = _cors_origins[0]
    response = client.post(path, content=b"x", headers={"Origin": origin, "Content-Length": "999999999", "Content-Type": "application/octet-stream"})
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "PAYLOAD_TOO_LARGE"
    assert response.headers.get("access-control-allow-origin") == origin
    assert response.headers.get("access-control-allow-credentials") == "true"
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("x-request-id")


def test_an_oversized_upload_from_another_site_gets_no_cors_grant(client):
    response = client.post("/api/school-settings/logo", content=b"x",
                           headers={"Origin": "https://evil.example", "Content-Length": "999999999", "Content-Type": "application/octet-stream"})
    assert response.status_code == 413
    assert "access-control-allow-origin" not in response.headers
