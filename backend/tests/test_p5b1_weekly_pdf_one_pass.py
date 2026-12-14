"""Phase 5 Batch 1 (A-052, NEW-P5-2; 14 Dec 2026): the weekly report PDF is
laid out once.

Before, render() built a whole document for every child only to count how
many sheets their week took (so the footer could say "Page 2 of 3" and the
signatures go on the last sheet), then built the real document: every page
was laid out twice and the school logo was encoded once per child. A
section's PDF took 8.1 s on production. Now the footers are drawn when the
document is complete (_ReportCanvas), so one layout pass does it all.

Checked by counting builds, not by timing. What a parent reads must not
change: the footer, the signatures and the "continued" line stay exactly
where they were, including for a child whose week runs over several sheets,
a child who is last in the PDF, and a single child's own download. (The
pages were also compared pixel by pixel with the old renderer at 60 and
150 dpi before the change: identical.)
"""
import io
import re

from pypdf import PdfReader
from reportlab.platypus import BaseDocTemplate

from app.services import weekly_report_pdf
from tests.test_p4b5_scripts_and_uploads import _page

PAGE_OF = re.compile(r"Page (\d+) of (\d+)")
SIGNATURES = "CLASS TEACHER PARENT OR GUARDIAN"


def _sheets(pdf: bytes) -> list[str]:
    return [p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages]


def _children():
    """Five children: two run over (3 and 5 sheets), the longest last."""
    return [
        _page(name="Asha Rao", sets=3),
        _page(name="Ravi Kumar", sets=30),
        _page(name="Meera Iyer", sets=2),
        _page(name="Kabir Khan", sets=0),
        _page(name="Zoya Sheikh", sets=60),
    ]


def _who(sheet: str) -> str | None:
    for name in ("Asha Rao", "Ravi Kumar", "Meera Iyer", "Kabir Khan", "Zoya Sheikh", "Solo Child"):
        if name in sheet:
            return name
    return None


def _check_footers(sheets: list[str]) -> list[tuple[str, int, int]]:
    """Each sheet's child, its number and that child's total, read from the
    footer ("Page i of n", or none for a one-sheet child) and checked
    against the order of the sheets themselves."""
    seen: list[tuple[str, int, int]] = []
    for sheet in sheets:
        who = _who(sheet)
        assert who, "every sheet names its child (the details, or the continued line)"
        found = PAGE_OF.findall(sheet)
        if found:
            ((i, n),) = found
            i, n = int(i), int(n)
        else:
            i, n = 1, 1
        seen.append((who, i, n))
        # Signatures on a child's last sheet only; "continued" on every later one.
        assert (SIGNATURES in sheet) == (i == n), (who, i, n)
        assert ("continued" in sheet) == (i > 1), (who, i, n)
    # The numbers run 1..n for each child, in order, with the right total.
    runs: dict[str, list[tuple[int, int]]] = {}
    for who, i, n in seen:
        runs.setdefault(who, []).append((i, n))
    for who, run in runs.items():
        total = len(run)
        assert run == [(k, total) for k in range(1, total + 1)], (who, run)
    return seen


def test_a_section_pdf_is_laid_out_once(monkeypatch):
    """Fails on d8d6c9d: 26 builds for 25 children."""
    builds = []
    real = BaseDocTemplate.build
    monkeypatch.setattr(BaseDocTemplate, "build", lambda self, *a, **k: builds.append(1) or real(self, *a, **k))
    pdf = weekly_report_pdf.render([_page(name=f"Child {i}") for i in range(25)])
    assert pdf[:4] == b"%PDF"
    assert len(builds) == 1


def test_footers_signatures_and_continued_lines_stay_on_the_right_sheets():
    """(guard) As before: "Page i of n" only for a child who runs over,
    signatures on each child's last sheet, "continued" from the second."""
    sheets = _sheets(weekly_report_pdf.render(_children()))
    seen = _check_footers(sheets)
    totals = {who: n for who, _i, n in seen}
    assert totals == {"Asha Rao": 1, "Ravi Kumar": 3, "Meera Iyer": 1, "Kabir Khan": 1, "Zoya Sheikh": 5}
    # Nothing dropped and no blank sheet: the sheets are exactly the children's.
    assert len(sheets) == sum(totals.values())
    assert [who for who, *_ in seen] == (
        ["Asha Rao"] + ["Ravi Kumar"] * 3 + ["Meera Iyer", "Kabir Khan"] + ["Zoya Sheikh"] * 5
    )


def test_a_childs_own_download_counts_their_sheets():
    """(guard) One child, one PDF (the student's and the teacher's single
    download): a long week still reads "Page 1 of 3" to "Page 3 of 3"."""
    sheets = _sheets(weekly_report_pdf.render([_page(name="Solo Child", sets=30)]))
    assert [n for _who, _i, n in _check_footers(sheets)] == [3, 3, 3]
    one = _sheets(weekly_report_pdf.render([_page(name="Solo Child")]))
    assert len(one) == 1 and not PAGE_OF.search(one[0]) and SIGNATURES in one[0]


def test_the_same_details_twice_are_still_two_children():
    """(guard) Children are counted by their place in the PDF, not by what
    their page holds: the same page given twice is two one-sheet children."""
    page = _page(name="Asha Rao")
    sheets = _sheets(weekly_report_pdf.render([page, page]))
    assert len(sheets) == 2
    assert all(SIGNATURES in s and not PAGE_OF.search(s) for s in sheets)


def test_an_empty_pdf_still_opens():
    """(guard) No children: the one "No reports." sheet, with no footer."""
    (sheet,) = _sheets(weekly_report_pdf.render([]))
    assert "No reports." in sheet and not PAGE_OF.search(sheet) and SIGNATURES not in sheet


def test_the_logo_is_embedded_once_and_a_damaged_one_is_left_out():
    """(guard) The logo's image objects (the picture and its transparency
    mask) appear once however many children; a damaged logo still gives a
    PDF without it (#202 review)."""
    from tests.test_school_logo import _png

    logo = _png()
    one = weekly_report_pdf.render([_page(name="Asha Rao")], logo)
    six = weekly_report_pdf.render([_page(name=f"Child {i}") for i in range(6)], logo)
    assert one.count(b"/Subtype /Image") >= 1
    assert six.count(b"/Subtype /Image") == one.count(b"/Subtype /Image")
    broken = weekly_report_pdf.render([_page(name="Asha Rao")], b"not a picture")
    assert broken[:4] == b"%PDF" and b"/Subtype /Image" not in broken


def test_a_footer_in_hindi_or_bengali_still_lands_on_every_sheet():
    """(guard) The footer is now drawn when the document is complete; a
    teacher's name in Bengali or Devanagari (shaped by pdf_text) still
    prints there, with the page count, on every sheet of a long week.
    (Compared pixel by pixel with the old renderer before the change:
    identical.)"""
    from tests.test_p4b5_scripts_and_uploads import BENGALI_NAME

    pages = [
        _page(name="Ravi Kumar", issued_by=BENGALI_NAME, sets=30),
        _page(name="Asha Rao", issued_by="नेहा बनर्जी", sets=1),
    ]
    sheets = _sheets(weekly_report_pdf.render(pages))
    assert len(sheets) == 4
    assert [PAGE_OF.findall(s) for s in sheets] == [[("1", "3")], [("2", "3")], [("3", "3")], []]
    assert all("Issued on 7 Dec 2026 by" in s for s in sheets)
