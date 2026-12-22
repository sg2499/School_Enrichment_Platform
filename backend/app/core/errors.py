"""Raising an error a person will read.

`message` is user-facing copy: the frontend shows it to the person as
written (frontend/lib/errors.ts, describeError). Only the server knows that it was the
transfer date, or the third attempt, so only the server can say so.

A message here is therefore written to the same standard as a label in the
UI (3 Oct 2026, after an audit of all 186 call sites found "Start 2FA setup
first by calling /2fa/setup.", "schoolId is required for SUPER_ADMIN." and
"Please contact the admin." -- sent to admins):

  * It says what happened and, where there is one, what to do next.
  * It uses the words on the screen, never the names in the code: "subject"
    not "board course", "Choose a school first" not "schoolId is required",
    "sign in" not "log in" (the button says Sign In).
  * It names the right person to ask for the reader's role -- see
    who_can_help(). A student is sent to their teacher; an admin is never
    told to "contact the admin".
  * It never contains an identifier, a route, an enum value or a field name.
    Anything a program needs goes in `details`.

`code` is for programs and is stable; rewording a message never needs a
frontend change. The reference the person can quote (requestId) is added to
every error response by app/core/error_handling.py.
"""
from fastapi import HTTPException


def api_error(status_code: int, code: str, message: str, details: dict | None = None):
    raise HTTPException(status_code=status_code, detail={"code": code, "message": message, "details": details or {}})


def who_can_help(role: str | None) -> str:
    """Who someone in this role goes to when they can't fix it themselves.

    Mirrors who actually holds the power in the product: a school admin
    manages that school's teacher and student accounts (routes_roster.py),
    and only a Super Admin manages admin accounts. Returned as a phrase that
    reads after "ask ..." / "contact ...".
    """
    if role == "STUDENT":
        return "your teacher or school admin"
    if role == "TEACHER":
        return "your school admin"
    if role in ("ADMIN", "SUPER_ADMIN"):
        return "your platform administrator"
    return "your school"


# When a sign-in or a new password waited its whole turn at the password
# check and still did not get one (Phase 6 Batch 2, NEW-P6-1:
# security.password_gate). One server serves every school, and the Admin way
# in is also the Super Admin's, so the first sentence names nobody's class or
# school: it has to be true for whoever reads it. The last one sends a
# student or a teacher to the person who can spread a class out (P6-D8:
# about ten at a time). "Half a minute", not "a few seconds": pressing again
# every few seconds used up the sign-ins one school address is allowed a
# minute (security.PASSWORD_GATE_MAX_WAITING).
_BUSY_SIGN_IN = "Lots of people are signing in to Krama right now."
_BUSY_TELL = {"STUDENT": "your teacher", "TEACHER": "your school admin", "ADMIN": "your platform administrator"}


def sign_in_busy_message(sign_in_as: str | None) -> str:
    """For the sign-in page, by the way in that was chosen. The Admin way in
    gets no last sentence: it is the Super Admin's too."""
    message = f"{_BUSY_SIGN_IN} Wait half a minute, then press Sign In again."
    tell = _BUSY_TELL.get(sign_in_as) if sign_in_as in ("STUDENT", "TEACHER") else None
    return f"{message} If it keeps happening, tell {tell}." if tell else message


def password_change_busy_message(role: str | None) -> str:
    """For choosing or changing a password, by the account's own role."""
    message = (
        "Lots of people are signing in to Krama right now, so your new password isn't saved yet. "
        "Wait half a minute, then save it again."
    )
    tell = _BUSY_TELL.get(role)
    return f"{message} If it keeps happening, tell {tell}." if tell else message


def password_changed_meanwhile_message(role: str | None) -> str:
    """A password change that found, after checking the current password,
    that the password had been changed or reset in the meantime."""
    message = (
        "Your password was changed somewhere else while this change was being saved, so this one wasn't made. "
        "Sign in with your newest password."
    )
    if role == "SUPER_ADMIN":
        return message
    return f"{message} If you don't know it, ask {who_can_help(role)}."


def security_action_password_changed_message(role: str | None) -> str:
    """New backup codes, a move to a new phone or turning two-factor off that
    found, after checking the account password, that it had been changed or
    reset in the meantime (R6-4)."""
    message = (
        "Your password was changed somewhere else while this was being done, so nothing was changed here. "
        "Sign in with your newest password."
    )
    if role == "SUPER_ADMIN":
        return message
    return f"{message} If you don't know it, ask {who_can_help(role)}."


# The sign-in page's three ways in, and which one each kind of account uses.
# A Super Admin signs in on the Admin tab: same steps (email, then a
# two-factor code), and the platform has only a handful of them. The names
# below are the words on that page's three choices
# (frontend/lib/signInCopy.ts, `tab`); the roles are named as the interface
# names them ("Super Admin", never a second name for the same role).
WAY_IN_FOR_ROLE = {"STUDENT": "STUDENT", "TEACHER": "TEACHER", "ADMIN": "ADMIN", "SUPER_ADMIN": "ADMIN"}
_WAY_IN_NAME = {"STUDENT": "Student", "TEACHER": "Teacher", "ADMIN": "Admin"}
_WHOSE_DETAILS = {
    "STUDENT": "a student's",
    "TEACHER": "a teacher's",
    "ADMIN": "a school admin's",
    "SUPER_ADMIN": "a Super Admin's",
}


def wrong_way_in_message(role: str | None) -> str:
    """What someone is told when their details are right but they chose the
    wrong way in on the sign-in page: whose details these are, and which
    choice takes them. Said only after the password has been checked, so it
    tells the account's owner something and nobody else anything."""
    way_in = WAY_IN_FOR_ROLE.get(role or "")
    if not way_in:
        return "These sign-in details belong to a different kind of account. Choose the right one above to sign in."
    return f"These are {_WHOSE_DETAILS[role]} sign-in details. Choose {_WAY_IN_NAME[way_in]} above to sign in."


# The words the curriculum studio puts on screen for each stored status
# (frontend/components/curriculum/shared.tsx STATUS_LABEL). A sentence about
# a status has to use the same words the person is looking at, and title-case
# alone gets two of them wrong: SME_REVIEW would read "Sme Review", which is
# the internal name showing through, and REVIEW and SME_REVIEW are one state
# to the person ("In Review") even though the ladder keeps them apart.
_STATUS_WORDS: dict[str, str] = {
    "DRAFT": "Draft",
    "REVIEW": "In Review",
    "SME_REVIEW": "In Review",
    "APPROVED": "Approved",
    "PUBLISHED": "Published",
    "ARCHIVED": "Archived",
}


def status_words(status: str | None) -> str:
    """SME_REVIEW -> "In Review". Stored status values are upper snake case;
    the interface shows them as words, and so should a sentence about them."""
    key = (status or "").strip().upper()
    if key in _STATUS_WORDS:
        return _STATUS_WORDS[key]
    return key.replace("_", " ").title() or "Unknown"
