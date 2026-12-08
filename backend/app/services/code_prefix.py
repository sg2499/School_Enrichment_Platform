"""A school's code prefix, and the account codes that use it (#274, Phase 3 Batch C, 4 Dec 2026).

Every sign-in code carries its school's prefix: Krama makes `STU-KICS-0001`
and `TCH-KICS-0001`, and a school that has its own codes types them in the
setup workbook's Code column as `KICS-0412`. Until now the prefix was the
first four letters of the school's name, worked out afresh each time, so
"Krama Demo School" and "Krama ICSE" both issued `KRAM` codes. Now each
school stores its own, unique on Krama (`schools.code_prefix`).

Because prefixes are unique, and a typed code must begin with its own
school's prefix and a hyphen, a typed code can only ever clash with a code of
the same school. So the workbook's check can say "this code is already used"
without revealing anything about another school (D11): the no-oracle rule in
school_setup_service.make_plan still holds.

A typed code can never look like an email address (no @) or a phone number
(it begins with letters), and never begins STU- or TCH- (a prefix may not be
STU or TCH), so it can't shadow another account at sign-in, where the email
or phone is looked up first, then the student code, then the teacher code
(services/auth_service.py).

Changing a school's prefix never rewrites a code already issued (D12, D13).
"""

from __future__ import annotations

import re
import string

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

PREFIX_MIN, PREFIX_MAX = 2, 6
RESERVED_PREFIXES = ("STU", "TCH")  # the start of every code Krama makes
CODE_MAX = 20
_PREFIX = re.compile(r"^[A-Z]{2,6}$")
_CODE = re.compile(r"^[A-Z0-9]+(?:-[A-Z0-9]+)+$")


def _letters(text: str | None) -> str:
    return re.sub(r"[^A-Za-z]", "", text or "").upper()


def name_prefix(school_name: str | None) -> str:
    """The prefix as codes were made before 4 Dec 2026: the first four
    letters of the name. Kept so the first choice for an existing school is
    the prefix its codes already carry."""
    return _letters(school_name)[:4] or "SCH"


def candidate_prefixes(school_name: str | None):
    """Prefixes to try for a school, best first, every one of them valid.

    The name's first four letters; then the first letter followed by the
    other words' letters ("Krama ICSE" gives KICS); then five and six
    letters; then the first four letters with one or two more added."""
    letters = _letters(school_name)
    words = [w for w in (_letters(part) for part in (school_name or "").split()) if w]
    base = letters[:4] or "SCH"
    raw = [base]
    if len(words) > 1:
        raw.append((words[0][0] + "".join(words[1:]))[:4])
    raw += [letters[:5], letters[:6]]
    raw += [base + a for a in string.ascii_uppercase]
    raw += [base + a + b for a in string.ascii_uppercase for b in string.ascii_uppercase]
    seen = set()
    for candidate in raw:
        if candidate in seen or not _PREFIX.match(candidate) or candidate in RESERVED_PREFIXES:
            continue
        seen.add(candidate)
        yield candidate


def normalise_prefix(text: str | None) -> str:
    return (text or "").strip().upper()


def prefix_problem(prefix: str) -> str | None:
    """Why a prefix typed by the Super Admin can't be used, or None. Its
    shape only; whether it is taken is prefix_taken_problem."""
    if not prefix:
        return "Enter the school's code prefix: 2 to 6 letters, like KICS."
    if not _PREFIX.match(prefix):
        return "The code prefix must be 2 to 6 letters, with no digits, spaces or symbols, like KICS."
    if prefix in RESERVED_PREFIXES:
        return f"{prefix} begins the codes Krama makes itself, so it can't be a school's prefix."
    return None


def _codes_beginning(db: Session, prefix: str, *, school_id_not: str | None):
    from app.models import Student, Teacher

    starts = (f"STU-{prefix}-", f"TCH-{prefix}-", f"{prefix}-")
    for model, column in ((Student, Student.student_code), (Teacher, Teacher.teacher_code)):
        query = db.query(model.school_id).filter(or_(*(func.upper(column).like(f"{s}%") for s in starts)))
        if school_id_not:
            query = query.filter(model.school_id != school_id_not)
        if query.first() is not None:
            return True
    return False


def prefix_taken_problem(db: Session, prefix: str, *, school_id: str | None = None) -> str | None:
    """Why a valid prefix is taken, for the Super Admin, or None: another
    school has it, or another school's people already have codes that begin
    with it (a prefix given up by a school that renamed it is not handed out
    again, so codes stay one school's)."""
    from app.models import School

    other = db.query(School).filter(School.code_prefix == prefix)
    if school_id:
        other = other.filter(School.id != school_id)
    other = other.first()
    if other is not None:
        return f"{other.name} already uses the code prefix {prefix}. Choose another."
    if _codes_beginning(db, prefix, school_id_not=school_id):
        return f"People at another school already have codes beginning {prefix}, so it can't be used. Choose another."
    return None


def allocate_prefix(db: Session, school_name: str | None, *, school_id: str | None = None) -> str:
    """The first free candidate for a school that has none yet."""
    for candidate in candidate_prefixes(school_name):
        if prefix_taken_problem(db, candidate, school_id=school_id) is None:
            return candidate
    raise RuntimeError("no free code prefix")  # 700 candidates per name: not reachable in practice


def ensure_prefix(db: Session, school) -> str:
    """The school's stored prefix, giving it one first if it has none (a
    school made before the column existed and missed by the migration, or a
    test fixture). Never falls back to the name: that was the bug (#274)."""
    if not school.code_prefix:
        school.code_prefix = allocate_prefix(db, school.name, school_id=school.id)
        db.flush()
    return school.code_prefix


# --- codes typed in the setup workbook ------------------------------------------------------


def normalise_code(text: str | None) -> str:
    return (text or "").strip().upper()


def code_problem(code: str, prefix: str | None, *, editing: bool = False) -> str | None:
    """Why a code typed in the workbook can't be used, or None. Said to the
    school's admin, about their own school's codes only.

    `editing` (8 Dec 2026, NEW-P4B2-8): the same rules, said for Edit on
    Teachers & Students, where a blank code is refused and the person keeps
    the code they have -- so "Leave Code blank" would be wrong there."""
    if not prefix:
        if editing:
            return "This school has no code prefix yet, so a code can't be typed. Keep their current code."
        return "This school has no code prefix yet, so codes can't be typed. Leave Code blank and Krama will make one."
    keep = f"Keep their current code, or type one that begins {prefix}-."
    if code.startswith(("STU-", "TCH-")):
        if editing:
            return f"Codes beginning STU- or TCH- are made by Krama. {keep}"
        return (
            f"Codes beginning STU- or TCH- are made by Krama. Leave Code blank for Krama to make one, "
            f"or type the school's own code beginning {prefix}-."
        )
    if not _CODE.match(code):
        return "Code can have letters, digits and single hyphens only, like " + f"{prefix}-0412."
    if len(code) > CODE_MAX:
        return f"Code can be at most {CODE_MAX} characters."
    if not code.startswith(f"{prefix}-"):
        if editing:
            return f"Codes at this school begin {prefix}-, like {prefix}-0412. {keep}"
        return f"Codes at this school begin {prefix}-, like {prefix}-0412. Leave Code blank for Krama to make one."
    return None
