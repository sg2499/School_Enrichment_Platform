"""Which school an admin request acts on, and which boards a school sees.

One rule for every admin route that takes a school (A-022, Phase 3 Group 6,
2 Dec 2026). Until then four route files each kept a private copy, and the
copies had drifted: two answered another school's id with 403 "You can only
manage ... your own school", which told the caller that the school (or the
record they had asked about) was real, and two let a Super Admin pass a
made-up school id straight through without checking it existed.

The platform rule is that another school's id gets exactly the answer a
made-up id gets: 404, with the same sentence. So:

  * SUPER_ADMIN must name a school (422 "Choose a school first.") and it
    must exist (404).
  * ADMIN acts on their own school, read server-side from their SchoolAdmin
    row. An admin account with no school link is 403 -- that is about the
    caller's own account, not about the school they asked for. Asking for
    any other school is the same 404 a made-up id gets.

Routes that reach the school through a record (a teaching assignment, a
calendar entry) pass that record's own not-found sentence, so another
school's record reads exactly like a record that does not exist.
"""
from sqlalchemy.orm import Session

from app.core.errors import api_error
from app.models import Board, School, SchoolAdmin, User

SCHOOL_NOT_FOUND = "That school couldn't be found."
ADMIN_NOT_LINKED = "Your admin account isn't linked to a school. Please contact your platform administrator."


def admin_school(
    db: Session,
    user: User,
    requested_school_id: str | None,
    *,
    not_found_message: str = SCHOOL_NOT_FOUND,
) -> School:
    """The school an ADMIN or SUPER_ADMIN request acts on, or an error."""
    if user.role == "SUPER_ADMIN":
        if not requested_school_id:
            api_error(422, "VALIDATION_ERROR", "Choose a school first.")
        school = db.get(School, requested_school_id)
        if not school:
            api_error(404, "NOT_FOUND", not_found_message)
        return school

    school_admin = db.query(SchoolAdmin).filter(SchoolAdmin.user_id == user.id).first()
    if not school_admin:
        api_error(403, "FORBIDDEN", ADMIN_NOT_LINKED)
    if requested_school_id and requested_school_id != school_admin.school_id:
        api_error(404, "NOT_FOUND", not_found_message)
    school = db.get(School, school_admin.school_id)
    if not school:
        api_error(403, "FORBIDDEN", ADMIN_NOT_LINKED)
    return school


# A school sees only its own board's content (#244, 19 Nov 2026). The school
# row holds the board as free text ("CISCE", "ICSE", "CBSE") and the board
# table holds its own spelling, so both are brought to one family name first.
BOARD_FAMILY = {"ICSE": "CISCE", "CISCE": "CISCE", "ISC": "CISCE", "CBSE": "CBSE", "CBSE / NCERT": "CBSE", "NCERT": "CBSE"}


def board_family(text: str | None) -> str:
    word = (text or "").strip().upper()
    return BOARD_FAMILY.get(word, word)


def _family_board_ids(db: Session, family: str) -> set[str]:
    return {b.id for b in db.query(Board).all() if family in (board_family(b.code), board_family(b.display_name))}


def school_board_ids(db: Session, school: School | None) -> set[str] | None:
    """The board ids a school may see, or None for no limit: no school, a
    school with no board set, or a board this table does not know (never
    lock a school out of everything over a spelling)."""
    family = board_family(school.board) if school and school.board else ""
    if not family:
        return None
    return _family_board_ids(db, family) or None


def school_board_ids_strict(db: Session, school: School) -> set[str]:
    """The board ids a school's saved board names, by family (A-025, Phase 4
    Batch 3): "ICSE" finds the CISCE board. Unlike school_board_ids, a board
    this table does not know gives no boards at all, never every board: the
    Question Bank, the setup template and the setup check must not show a
    school the other board's content over a spelling. Callers keep their
    own rule for a school with no board saved."""
    family = board_family(school.board) if school.board else ""
    return _family_board_ids(db, family) if family else set()


# What people read for a board (P4-D9, A-048, Phase 4 Batch 3). The board
# row's code for the Council's board is CISCE; schools, parents and Krama's
# own brand line call it ICSE, so every login reads "ICSE". The stored code
# does not change. This reverses #244's "CISCE in the Board filter".
BOARD_LABEL = {"CISCE": "ICSE", "CBSE": "CBSE"}


def board_label(text: str | None, fallback: str | None = None) -> str:
    """The name a person reads for a board code or saved board text: "ICSE"
    for CISCE, ICSE or ISC; "CBSE" for CBSE or NCERT; otherwise `fallback`
    (a board row's display name) or the text as saved. "" for no board."""
    word = (text or "").strip()
    if not word:
        return ""
    return BOARD_LABEL.get(board_family(word)) or (fallback or "").strip() or word
