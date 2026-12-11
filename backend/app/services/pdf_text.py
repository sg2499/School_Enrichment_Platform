"""Hindi and Bengali on the PDFs (A-033, Phase 4 Batch 5, 9 Dec 2026).

The report card and the weekly report are drawn in Latin-only fonts, so a
name, note or remark typed in Devanagari or Bengali used to print as boxes.
These scripts also need shaping: letters join (प + ् + र is one shape, प्र)
and a vowel sign can be drawn before the letter it follows in typing (ि).

ReportLab 5.0.1 shapes text with HarfBuzz (the `uharfbuzz` package), but:

- only inside a Paragraph; a plain canvas.drawString is not shaped, so a
  one-line canvas draw of typed text goes through a Paragraph here (`draw`);
- it shapes a whole word in the font of the word's first piece, and guesses
  the script from the word's first letter. So every word is given one font
  and one script: a word holding Devanagari or Bengali letters is set in that
  script's Noto font (the Google Fonts builds carry ASCII and Latin-1 too, so
  "(प्रिया)" or "1.प्रिया" stays whole), and where letters change script
  inside a word ("Mr.शर्मा") a real space is put in ("Mr. शर्मा"). A space is
  the only break ReportLab shapes across;
- every other character it treats as a break (a tab, a zero-width space and
  so on) is read as a space, because a zero-width space between two fonts
  crashes its font subsetter.

Text with no Devanagari or Bengali in it takes exactly the old path, so an
English PDF comes out byte for byte as before. If the bundled fonts or
`uharfbuzz` are missing, Indic text also takes the old path (it prints as
boxes again) rather than failing the PDF.

Other Indian scripts (Tamil, Gujarati, Urdu, ...) are not covered yet.
"""
from __future__ import annotations

import logging
import re
import threading
import unicodedata
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph
from reportlab.platypus.paragraph import _wsc

logger = logging.getLogger(__name__)

_FONTS = Path(__file__).resolve().parent.parent / "assets" / "fonts"

# Which Noto face stands in for each Latin face the two PDFs use.
SANS, SANS_SEMI, SANS_BOLD, SERIF, SERIF_SEMI = "sans", "sans-semi", "sans-bold", "serif", "serif-semi"
_WEIGHT = {
    "Helvetica": SANS,
    "Helvetica-Oblique": SANS,
    "Helvetica-Bold": SANS_BOLD,
    "WR-Sans": SANS,
    "WR-SansMedium": SANS,
    "WR-SansSemi": SANS_SEMI,
    "WR-SansBold": SANS_BOLD,
    "WR-Serif": SERIF_SEMI,
    "WR-SerifItalic": SERIF,
}
_FILES = {
    SANS: "Sans{script}-Regular.ttf",
    SANS_SEMI: "Sans{script}-SemiBold.ttf",
    SANS_BOLD: "Sans{script}-Bold.ttf",
    SERIF: "Serif{script}-Regular.ttf",
    SERIF_SEMI: "Serif{script}-SemiBold.ttf",
}
_SCRIPTS = {"Deva": "Devanagari", "Beng": "Bengali"}
LATIN = "Latn"

_INDIC = re.compile("[\u0900-\u09ff\ua8e0-\ua8ff\u1cd0-\u1cff]")
_BREAK = re.compile(f"([{re.escape(_wsc)}]+)")
_VIRAMA = {"\u094d", "\u09cd"}
_DANDAS = {"\u0964", "\u0965"}
_JOINERS = {"\u200c", "\u200d"}

_ready: bool | None = None

# The PDF routes are plain functions, so FastAPI runs them on a thread pool.
# When ReportLab shapes a glyph that has no character of its own, it gives it
# a private code in the font object every PDF shares, checking for a free
# code and then taking it. Two PDFs shaping at once could take the same code
# for two glyphs and print a wrong letter from then on. So one PDF is built at
# a time (render() in both PDF modules holds this); a build takes a fraction
# of a second.
RENDER_LOCK = threading.RLock()


def _font_name(script: str, weight: str) -> str:
    return f"IN-{script}-{weight}"


def _register() -> bool:
    """Registers the bundled Noto faces once. False (and the old output) if
    `uharfbuzz` or any font file is missing."""
    global _ready
    if _ready is not None:
        return _ready
    try:
        import uharfbuzz  # noqa: F401  (ReportLab shapes only when this imports)

        for script, family in _SCRIPTS.items():
            for weight, pattern in _FILES.items():
                name = _font_name(script, weight)
                if name not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont(name, str(_FONTS / ("Noto" + pattern.format(script=family)))))
        _ready = True
    except Exception:  # a missing font must never stop a PDF
        logger.warning("Hindi and Bengali fonts unavailable; such text prints as boxes", exc_info=True)
        _ready = False
    return _ready


def available() -> bool:
    return _register()


def has_indic(text) -> bool:
    return bool(text) and _INDIC.search(str(text)) is not None


def _needs_shaping(text: str) -> bool:
    return has_indic(text) and _register()


def _script(ch: str) -> str | None:
    """The script a letter belongs to, or None for a digit, punctuation mark
    or other neutral character (the danda is shared by both scripts)."""
    o = ord(ch)
    if o in (0x964, 0x965):
        return None
    if 0x900 <= o <= 0x97F or 0xA8E0 <= o <= 0xA8FF or 0x1CD0 <= o <= 0x1CFF:
        return "Deva"
    if 0x980 <= o <= 0x9FF:
        return "Beng"
    if ch.isalpha():
        return LATIN
    return None


def _covers(script: str, weight: str, ch: str) -> bool:
    font = pdfmetrics.getFont(_font_name(script, weight))
    return ord(ch) in font.face.charToGlyph


def words(token: str, weight: str = SANS, near: str | None = None, near_indic: str | None = None) -> list[tuple[str, str]]:
    """Splits one break-free token into (script, text) words, each with one
    letter script and one font. Neutral characters stay with the letters
    before them (or after them, at the start of the token). A token with no
    letters at all (a danda typed after a space, say) takes `near`, the
    script of the letters next to it. A danda is never set in a Latin face,
    which has none: it takes `near_indic`, the script of the nearest Hindi
    or Bengali word. Any other character the script's font lacks goes into
    a Latin word of its own."""
    _register()
    scripts = [_script(c) for c in token]
    current = next((s for s in scripts if s), near or LATIN)
    out: list[list[str]] = []
    for ch, script in zip(token, scripts):
        if script:
            current = script
        key = current
        if key == LATIN and ch in _DANDAS:
            key = near_indic or "Deva"
        if key != LATIN and not _covers(key, weight, ch):
            key = LATIN
        if out and out[-1][0] == key:
            out[-1][1] += ch
        else:
            out.append([key, ch])
    return [(k, t) for k, t in out]


def _markup(text: str, latin_font: str) -> tuple[str, str]:
    """Paragraph markup for text holding Indic letters, and the script of its
    first Indic word."""
    weight = _WEIGHT.get(latin_font, SANS)
    first = None
    out: list[str] = []
    tokens = [t for t in _BREAK.split(text) if t]
    letters = [[s for s in map(_script, t) if s] for t in tokens]
    indic = [[s for s in found if s != LATIN] for found in letters]

    def nearest(found: list[list[str]], i: int) -> str | None:
        before = next((f[-1] for f in reversed(found[:i]) if f), None)
        return before or next((f[0] for f in found[i + 1 :] if f), None)

    for i, token in enumerate(tokens):
        if _BREAK.fullmatch(token):
            out.append(" ")
            continue
        pieces = []
        for script, piece in words(token, weight, nearest(letters, i), nearest(indic, i)):
            if script == LATIN:
                pieces.append(f'<font name="{latin_font}">{escape(piece)}</font>')
            else:
                first = first or script
                pieces.append(f'<font name="{_font_name(script, weight)}">{escape(piece)}</font>')
        out.append(" ".join(pieces))
    return "".join(out), first or "Deva"


def paragraph(text, style: ParagraphStyle) -> Paragraph:
    """A Paragraph of plain text (escaped, as before). Text holding Hindi or
    Bengali is shaped in the matching Noto face."""
    text = str(text if text is not None else "")
    if not _needs_shaping(text):
        return Paragraph(escape(text), style)
    markup, first = _markup(text, style.fontName)
    # The paragraph's own font must be a shaping-capable one, or ReportLab
    # shapes nothing; the Latin words keep their face through the markup.
    base = _font_name(first, _WEIGHT.get(style.fontName, SANS))
    shaped = ParagraphStyle(f"{style.name}-in", parent=style, fontName=base, shaping=1)
    return Paragraph(markup, shaped)


def _line(text: str, font: str, size: float, color=None) -> tuple[Paragraph, float]:
    style = ParagraphStyle("in-line", fontName=font, fontSize=size, leading=size * 1.2)
    if color is not None:
        style.textColor = color
    p = paragraph(text, style)
    p.wrap(1e6, 1e6)
    return p, max(p.getActualLineWidths0() or [0.0])


def width(text: str, font: str, size: float) -> float:
    """The drawn width, shaped for Indic text."""
    text = str(text or "")
    if not _needs_shaping(text):
        return pdfmetrics.stringWidth(text, font, size)
    return _line(text, font, size)[1]


def clusters(text: str) -> list[str]:
    """Letters as a reader sees them: a consonant with its vowel signs and any
    consonants joined to it by a virama stay together."""
    out: list[str] = []
    for ch in text:
        joined = out and (unicodedata.category(ch).startswith("M") or ch in _JOINERS or out[-1][-1] in _VIRAMA or out[-1][-1] in _JOINERS)
        if joined:
            out[-1] += ch
        else:
            out.append(ch)
    return out


def cut(text: str, limit: int) -> str:
    """At most `limit` characters, ending "…" when cut; never mid-letter."""
    text = str(text or "")
    if len(text) <= limit:
        return text
    kept = ""
    for part in clusters(text):
        if len(kept) + len(part) > limit - 1:
            break
        kept += part
    return kept.rstrip() + "…"


def clip(text: str, font: str, size: float, room: float) -> str:
    """Cut to fit `room`, ending "…"; never mid-letter."""
    text = str(text or "")
    if width(text, font, size) <= room:
        return text
    if not _needs_shaping(text):
        while text and pdfmetrics.stringWidth(text + "…", font, size) > room:
            text = text[:-1]
        return text.rstrip() + "…"
    # R4-6 (11 Dec 2026): the longest run of letters that fits with "…" is
    # found by halving, so a long line is shaped about log2(n) times instead
    # of once per letter dropped (a 255-letter Hindi school name took about
    # 7 s a page). parts[:fits] always fits; parts[:too_long] never does.
    parts = clusters(text)
    fits, too_long = 0, len(parts)
    while too_long - fits > 1:
        mid = (fits + too_long) // 2
        if width("".join(parts[:mid]) + "…", font, size) <= room:
            fits = mid
        else:
            too_long = mid
    return "".join(parts[:fits]).rstrip() + "…"


def first_letter(word: str) -> str:
    """A word's first letter as a reader sees it (प्रिया gives प्रि)."""
    parts = clusters(word)
    return parts[0].upper() if parts else ""


def draw(canvas, x: float, y: float, text: str, *, align: str = "left") -> None:
    """One line at baseline y in the canvas's current font, size and fill.
    Plain text is drawn exactly as before; Indic text is shaped."""
    text = str(text or "")
    if not _needs_shaping(text):
        {"left": canvas.drawString, "right": canvas.drawRightString, "center": canvas.drawCentredString}[align](x, y, text)
        return
    size = canvas._fontsize
    p, drawn = _line(text, canvas._fontname, size, canvas._fillColorObj)
    left = x - drawn if align == "right" else x - drawn / 2 if align == "center" else x
    # A Paragraph's first baseline sits fontSize below its top (ReportLab's
    # paraFontSizeHeightOffset); one line is one leading tall.
    p.drawOn(canvas, left, y - (p.height - size))
