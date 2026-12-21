"""Per-device session tracking (2026-08-19 security hardening, session
hygiene).

Companion to the sliding-renewal JWT mechanics in core/security.py and
dependencies.py's get_current_user -- this is the persistence layer behind
"where am I logged in" and "sign out this one device" on the Security
Settings page. See app/models/models.py's UserSession docstring for why a
session's id is stable across renewals (it's the JWT's "sid" claim) while
its underlying token keeps rotating.

Also owns the one new piece of policy this feature adds: an absolute
session lifetime per role, independent of the existing sliding-renewal
window. Before this, an actively-used token could renew forever -- exactly
the point for a student mid-exam, but a real gap for the highest-value
accounts, where an indefinitely-alive session on a shared or compromised
device is a standing risk. ADMIN/SUPER_ADMIN sessions now hard-expire and
require a fresh login (and, since 2FA is mandatory for those roles, a fresh
second factor) after MAX_SESSION_LIFETIME_MINUTES regardless of activity;
TEACHER/STUDENT keep the existing "stays alive while actively used" model,
matching MANDATORY_2FA_ROLES' own judgment that these are the accounts
worth a stricter ceiling.
"""
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy.orm import Session

# The person's address, not Render's ingress hop (#213): the same rule the
# rate limits use, see app/core/rate_limit.py.
from app.core.rate_limit import trusted_client_address
from app.models import User, UserSession

# Absolute session lifetime, checked against UserSession.created_at
# regardless of how recently the token was last renewed. Unset roles (via
# .get() below) have no absolute cap -- only the existing sliding-renewal
# idle timeout applies, same behavior as before this feature existed.
MAX_SESSION_LIFETIME_MINUTES_BY_ROLE: dict[str, int] = {
    "SUPER_ADMIN": 12 * 60,   # 12 hours -- platform-wide access, highest value target
    "ADMIN": 12 * 60,         # 12 hours -- whole-school access
    # B11 fix (30 Sep 2026 review): STUDENT sessions previously had no
    # absolute ceiling at all -- an actively-used session on a shared school
    # computer could renew forever. Paired with the shorter idle window in
    # core/security.py's ACCESS_TOKEN_EXPIRE_MINUTES_BY_ROLE.
    "STUDENT": 10 * 60,       # 10 hours -- a school day plus evening homework, not indefinite
    # NEW-A007-1 (Phase 3, D19, 3 Dec 2026): teachers had no ceiling. A
    # teacher's session on a shared staffroom computer opens every child's
    # work in their classes; twelve hours is a school day and an evening of
    # marking, the same as the admins'.
    "TEACHER": 12 * 60,
}


# A-007 (1 Dec 2026, Shailesh: "30 mins"): a student's session ends after
# this long with nothing done in it. School children share computers -- a
# lab, a library, a sibling's laptop -- and a child who closes the tab
# without signing out used to leave the next child able to open their
# dashboard from the browser's history for 4 to 8 hours (the token's own
# sliding window), with every answer recorded as the first child's.
#
# Measured from UserSession.last_seen_at, which get_current_user moves at
# most every two minutes while the session is in use (dependencies.py's
# active_sessions_cache), so the limit holds to within about two minutes --
# unlike the token, which renews on any request past half its life.
#
# Two things do not count as idle or as activity:
#   * a mock paper the student is sitting, until its deadline (a child
#     working on paper can go a long time without the page sending anything,
#     and papers run up to four hours -- see session_has_live_sitting;
#     only the session that was in use when the paper began);
#   * a request the app makes on its own, such as a result page asking
#     every minute whether its marks are in (dependencies.py skips the touch
#     for those, BACKGROUND_REQUEST_HEADER).
# The absolute ten-hour cap below still applies to every student session.
STUDENT_IDLE_MINUTES = 30

# How long after a mock paper's deadline the exemption still holds. The page
# hands the paper in at the deadline itself (SitPaper.tsx), and the server a
# little after (mock_sitting_service.GRACE): a child who typed nothing in
# the last half hour must not be signed out by that very request.
SITTING_EXEMPTION_AFTER_DEADLINE = timedelta(minutes=5)

# NEW-A007-1 (Phase 3, D19, 3 Dec 2026): a teacher's session ends after two
# hours with nothing done in it. Teachers share staffroom computers too, and a
# teacher's session opens their classes' work. Two hours, not thirty minutes:
# a teacher marks on paper, teaches a period and comes back to the screen.
# No mock-paper exemption: that is for a child sitting a paper.
TEACHER_IDLE_MINUTES = 2 * 60

IDLE_MINUTES_BY_ROLE: dict[str, int] = {
    "STUDENT": STUDENT_IDLE_MINUTES,
    "TEACHER": TEACHER_IDLE_MINUTES,
}

# Said on the sign-in page when the idle limit ends a session, one sentence
# per role that has the limit.
STUDENT_IDLE_MESSAGE = (
    "You were signed out after 30 minutes with no activity, so the next person on this "
    "computer can't open your work. Sign in again to carry on."
)
TEACHER_IDLE_MESSAGE = (
    "You were signed out after 2 hours with no activity, so the next person on this "
    "computer can't open your classes' work. Sign in again to carry on."
)
IDLE_MESSAGE_BY_ROLE: dict[str, str] = {
    "STUDENT": STUDENT_IDLE_MESSAGE,
    "TEACHER": TEACHER_IDLE_MESSAGE,
}

# Said when a session reaches its role's absolute cap. Teachers had theirs
# from NEW-A007-1; the other roles were told "This session has ended" with
# no reason until R3-3 (4 Dec 2026), which read as a fault the morning after.
TEACHER_LIFETIME_MESSAGE = "Your session has reached its 12-hour limit. Sign in again to carry on."
LIFETIME_MESSAGE_BY_ROLE: dict[str, str] = {
    "STUDENT": "Your session has reached its 10-hour limit, so you have been signed out. Sign in again to carry on.",
    "TEACHER": TEACHER_LIFETIME_MESSAGE,
    "ADMIN": "Your session has reached its 12-hour limit, so you have been signed out. Sign in again to carry on.",
    "SUPER_ADMIN": "Your session has reached its 12-hour limit, so you have been signed out. Sign in again to carry on.",
}

# Said when a session was signed out on purpose (R3-3). Only the person can do
# that: Sign Out in another tab of this browser, which shares the session, or,
# for an admin, signing this device out from the Security page. Every other
# way a session ends (a password change, signing out of all devices, a
# deactivation, a suspended school) is caught earlier with its own sentence.
SIGNED_OUT_MESSAGE_BY_ROLE: dict[str, str] = {
    "STUDENT": "You signed out of Krama in another tab, so this page is signed out too. Sign in again to carry on.",
    "TEACHER": "You signed out of Krama in another tab, so this page is signed out too. Sign in again to carry on.",
    "ADMIN": "This device was signed out, from another tab or from your Security page. Sign in again to carry on.",
    "SUPER_ADMIN": "This device was signed out, from another tab or from your Security page. Sign in again to carry on.",
}


def _aware_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def start_session(db: Session, user: User, request: Request | None = None) -> str:
    """Create a new UserSession row for a fresh login and return its id,
    which the caller embeds as the JWT's "sid" claim."""
    ip_address = None
    user_agent = None
    if request is not None:
        try:
            ip_address = trusted_client_address(request)
        except Exception:
            ip_address = None
        user_agent = request.headers.get("user-agent")
    session = UserSession(user_id=user.id, ip_address=ip_address, user_agent=user_agent)
    db.add(session)
    db.flush()  # populate session.id without committing yet -- caller commits
    return session.id


def touch_session(db: Session, session_id: str) -> None:
    """Bump last_seen_at for an active session. Caller is responsible for
    debouncing this (see dependencies.py's active_sessions_cache) -- calling
    it on every single request would mean a DB write per request for every
    logged-in user, the same reasoning that already applies to
    _update_user_activity()'s last_active_at."""
    session = db.get(UserSession, session_id)
    if session and not session.revoked_at:
        session.last_seen_at = datetime.now(timezone.utc)
        db.commit()


def _past_lifetime(session: UserSession, role: str, now: datetime) -> bool:
    """True when this row has outlived its role's absolute cap. A row with no
    start time cannot show it is within the cap, so it is treated as past it
    (the column has a server default; before this helper such a row failed
    the request outright)."""
    lifetime_minutes = MAX_SESSION_LIFETIME_MINUTES_BY_ROLE.get(role)
    if lifetime_minutes is None:
        return False
    if session.created_at is None:
        return True
    return now - _aware_utc(session.created_at) > timedelta(minutes=lifetime_minutes)


def is_session_valid(db: Session, session_id: str, role: str) -> bool:
    """False if the session was explicitly revoked, has no record at all
    (e.g. a pre-migration token that never had a UserSession row -- treated
    as invalid once this check is live, forcing a clean re-login rather than
    silently trusting an untracked session), or has outlived this role's
    absolute lifetime cap."""
    session = db.get(UserSession, session_id)
    if not session or session.revoked_at:
        return False
    return not _past_lifetime(session, role, datetime.now(timezone.utc))


def session_reached_lifetime(db: Session, session_id: str, role: str) -> bool:
    """True when this session exists, was not revoked, and has outlived its
    role's absolute cap: the one reason is_session_valid refuses that a
    teacher is told about in their own words (TEACHER_LIFETIME_MESSAGE)."""
    session = db.get(UserSession, session_id)
    if not session or session.revoked_at:
        return False
    return _past_lifetime(session, role, datetime.now(timezone.utc))


def session_has_live_sitting(db: Session, user_id: str, last_seen: datetime, now: datetime) -> bool:
    """True while this session belongs to a mock paper the student is
    sitting and whose time has not run out, or ran out moments ago
    (SITTING_EXEMPTION_AFTER_DEADLINE: the hand-in at the deadline must not
    be what signs them out).

    "This session", not "this student": the exemption covers only a session
    that was still in use when the sitting began -- last seen no earlier
    than STUDENT_IDLE_MINUTES before the sitting started. The margin is
    there because last_seen_at is written at most every two minutes, so the
    session that started the paper can read a moment earlier than the start.
    Without this rule, a session that had already ended on another computer
    (its token still valid for hours) came back the moment the same child
    started a mock anywhere else, and stayed back -- found 1 Dec 2026 after
    A-007 went live, and fixed the same evening.

    Compared in Python, not SQL, because SQLite hands timestamps back
    without their zone (see _aware_utc); a student has at most a handful of
    sittings in progress, so this reads almost nothing."""
    from app.models import MockPaperSitting, Student

    sittings = (
        db.query(MockPaperSitting.started_at, MockPaperSitting.deadline_at)
        .join(Student, Student.id == MockPaperSitting.student_id)
        .filter(Student.user_id == user_id, MockPaperSitting.status == "IN_PROGRESS")
        .all()
    )
    last_seen = _aware_utc(last_seen)
    margin = timedelta(minutes=STUDENT_IDLE_MINUTES)
    return any(
        _aware_utc(deadline) + SITTING_EXEMPTION_AFTER_DEADLINE > now
        and last_seen >= _aware_utc(started) - margin
        for started, deadline in sittings
        if started is not None and deadline is not None
    )


def is_session_idle(db: Session, session_id: str, user: User) -> bool:
    """True if nothing has been done in this session for its role's idle
    limit: 30 minutes for a student (A-007), 2 hours for a teacher
    (NEW-A007-1). Admins: always False (their token's own window applies).

    Reads only. It deliberately does not stamp revoked_at: an idle session
    cannot come back, because the touch that would move last_seen_at runs
    only after the session has passed this check (dependencies.py), and the
    mock-paper exemption covers only a session that was in use when its
    paper began (session_has_live_sitting). A write here would put a commit
    on every request's sign-in check.
    """
    if IDLE_MINUTES_BY_ROLE.get(user.role) is None:
        return False
    session = db.get(UserSession, session_id)
    if session is None:
        return False  # is_session_valid has already refused a missing row
    return _is_idle_row(db, session, user, datetime.now(timezone.utc))


def _is_idle_row(db: Session, session: UserSession, user: User, now: datetime) -> bool:
    """is_session_idle's rule, on a row already read."""
    idle_minutes = IDLE_MINUTES_BY_ROLE.get(user.role)
    if idle_minutes is None:
        return False
    # A row from before the column had a value, if any: its start is the
    # last moment it is known to have been used.
    last_seen = session.last_seen_at or session.created_at
    if last_seen is None:
        return False
    if now - _aware_utc(last_seen) <= timedelta(minutes=idle_minutes):
        return False
    if user.role != "STUDENT":
        return True
    return not session_has_live_sitting(db, user.id, last_seen, now)


def session_is_live(db: Session, session: UserSession, user: User, now: datetime) -> bool:
    """Whether this sign-in can still be used: the rules get_current_user
    applies to a session row, read from the row (#10, Phase 6). Revoked, past
    the role's cap, idle past the role's limit, or begun before every
    session of the account was ended (session_invalidated_at, which refuses
    every token issued before it) -- each of these is a device that can no
    longer do anything, and the Security page must not list it.

    Not password_changed_at: changing a password with "keep me signed in"
    keeps the session that made the change, whose row began before it; every
    other row is revoked by the change itself (routes_auth.change_password)."""
    if session.revoked_at:
        return False
    if _past_lifetime(session, user.role, now):
        return False
    if user.session_invalidated_at is not None and session.created_at is not None:
        if _aware_utc(session.created_at) < _aware_utc(user.session_invalidated_at):
            return False
    return not _is_idle_row(db, session, user, now)


def revoke_session(db: Session, session_id: str) -> None:
    session = db.get(UserSession, session_id)
    if session and not session.revoked_at:
        session.revoked_at = datetime.now(timezone.utc)
        db.commit()


def revoke_all_sessions_for_user(db: Session, user_id: str) -> None:
    """Marks every one of this user's sessions revoked, for the sessions
    list to reflect reality. This is a bookkeeping companion to
    force_logout_user()'s session_invalidated_at timestamp in
    auth_service.py, which is what actually rejects every outstanding token
    immediately (iat-based, no per-row lookup needed) -- that mechanism is
    left as the primary enforcement path since it doesn't depend on every
    old token having carried a "sid" claim."""
    db.query(UserSession).filter(
        UserSession.user_id == user_id, UserSession.revoked_at.is_(None)
    ).update({"revoked_at": datetime.now(timezone.utc)})


def list_active_sessions(db: Session, user: User) -> list[UserSession]:
    """This account's sign-ins that can still be used, most recently active
    first: the Security page's Signed-In Devices and its "all N devices".
    Rows that ended on their own (the cap, the idle limit) are never stamped
    revoked_at, so they are judged here by the same rules as a request
    (session_is_live). Compared in Python for the reason given in
    session_has_live_sitting; an account has at most a few hundred rows."""
    now = datetime.now(timezone.utc)
    rows = (
        db.query(UserSession)
        .filter(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
        .order_by(UserSession.last_seen_at.desc())
        .all()
    )
    return [row for row in rows if session_is_live(db, row, user, now)]
