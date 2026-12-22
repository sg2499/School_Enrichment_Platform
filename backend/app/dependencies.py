import logging
import secrets
from datetime import datetime, timezone

from cachetools import TTLCache
from fastapi import BackgroundTasks, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.config import ACCESS_TOKEN_EXPIRE_MINUTES
from app.core.cookies import (
    CSRF_COOKIE_NAME,
    csrf_cookie_values,
    CSRF_HEADER_NAME,
    named_role,
    read_session_token,
    set_session_cookie,
    touch_csrf_cookie,
)
from app.core.errors import api_error, who_can_help
from app.core.security import (
    create_access_token,
    decode_token,
    expire_minutes_for_role,
    password_fingerprint,
)
from app.database import SessionLocal, get_db
from app.models import Student, Teacher, User
from app.services.session_service import (
    IDLE_MESSAGE_BY_ROLE,
    LIFETIME_MESSAGE_BY_ROLE,
    SIGNED_OUT_MESSAGE_BY_ROLE,
    STUDENT_IDLE_MESSAGE,
    is_session_idle,
    is_session_valid,
    session_reached_lifetime,
    touch_session,
)

logger = logging.getLogger("school_enrichment")

PASSWORD_CHANGED_MESSAGE = (
    "Your password was changed, so this session has ended. Please sign in with your new password."
)
ALL_DEVICES_SIGNED_OUT_MESSAGE = "You've been signed out of all devices. Please sign in again."
# #290 (Phase 6 Batch 3b): a teacher signed out because an admin corrected the
# email or mobile they sign in with is told so, and by whom.
CONTACT_CHANGED_MESSAGE_BY_ROLE = {
    "ADMIN": (
        "Your school admin changed the email or mobile you sign in with, so you've been signed out. "
        "Sign in again with your teacher code or your new details; your password is the same."
    ),
    "SUPER_ADMIN": (
        "The Krama team changed the email or mobile you sign in with, so you've been signed out. "
        "Sign in again with your teacher code or your new details; your password is the same."
    ),
}


def _all_sessions_ended_sentence(db, user: User) -> str:
    """Why every session of this account was ended (session_invalidated_at).

    A teacher whose email or mobile an admin corrected (#290) is told that.
    The correction writes the same instant into the teacher's own audit row
    (sessionsEndedAt) as into session_invalidated_at, so the two are matched
    exactly, to the second, not by when the row was written: on Postgres a
    row's created_at is its transaction's start, which can be seconds
    earlier when the edit waited for the school lock. The last few such
    rows are read, so a later name correction doesn't hide the reason; a
    later sign-out of all devices has another stamp, and keeps its own
    sentence. Only ever read on a refusal, and never raises: anything odd
    falls back on the all-devices sentence."""
    if user.role != "TEACHER" or user.session_invalidated_at is None:
        return ALL_DEVICES_SIGNED_OUT_MESSAGE
    sentence = ALL_DEVICES_SIGNED_OUT_MESSAGE
    try:
        import json

        from app.models import AuditLog

        stamp = _as_aware_utc(user.session_invalidated_at)
        rows = (
            db.query(AuditLog.event_data_json)
            .filter(AuditLog.user_id == user.id, AuditLog.event_type == "account.details_changed_by_admin")
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(10)
        )
        for (raw,) in rows:
            details = json.loads(raw or "{}")
            ended = details.get("sessionsEndedAt")
            if ended and _as_aware_utc(datetime.fromisoformat(ended)) == stamp:
                sentence = CONTACT_CHANGED_MESSAGE_BY_ROLE.get(details.get("byRole"), ALL_DEVICES_SIGNED_OUT_MESSAGE)
                break
    except Exception:
        logger.warning("Couldn't read why user %s was signed out", user.id, exc_info=True)
        sentence = ALL_DEVICES_SIGNED_OUT_MESSAGE
    return sentence


NOT_SIGNED_IN_MESSAGE_BY_ROLE = {
    "STUDENT": "You're not signed in to Krama as a student in this browser. Sign in to carry on.",
    "TEACHER": "You're not signed in to Krama as a teacher in this browser. Sign in to carry on.",
    "ADMIN": "You're not signed in to Krama as an admin in this browser. Sign in to carry on.",
    "SUPER_ADMIN": "You're not signed in to Krama as an admin in this browser. Sign in to carry on.",
}
SESSION_NOT_ON_RECORD_MESSAGE = "This sign-in is no longer on record, so this page is signed out. Sign in again to carry on."


def _signed_out_sentence(db, session_id: str, user: User) -> str:
    """Why a session row was ended, for a session that is not past its cap
    (R3-3). A password change, a reset by an admin and signing out of all
    devices also end the rows, and are normally caught by the token checks
    above; a token issued in the same second as the change slips past those
    (they compare whole seconds), so the row's own end time is matched
    against them here. Otherwise it was a sign-out on purpose."""
    from app.models import UserSession

    row = db.get(UserSession, session_id)
    if row is None:
        # No record of this sign-in at all (its account's rows were removed):
        # nobody signed it out, so the sign-out sentence would be untrue.
        return SESSION_NOT_ON_RECORD_MESSAGE
    ended = _as_aware_utc(row.revoked_at) if row.revoked_at else None
    if ended is not None:
        for changed_at, sentence in (
            (user.password_changed_at, PASSWORD_CHANGED_MESSAGE),
            (user.session_invalidated_at, None),
        ):
            if changed_at is not None and abs((ended - _as_aware_utc(changed_at)).total_seconds()) <= 5:
                return sentence or _all_sessions_ended_sentence(db, user)
    return SIGNED_OUT_MESSAGE_BY_ROLE.get(user.role, SIGNED_OUT_MESSAGE_BY_ROLE["ADMIN"])

bearer_scheme = HTTPBearer(auto_error=False)

active_users_cache = TTLCache(maxsize=10000, ttl=120)

# Debounces UserSession.last_seen_at writes the same way active_users_cache
# debounces last_active_at above -- one DB write per session per TTL window,
# not one per request.
active_sessions_cache = TTLCache(maxsize=10000, ttl=120)

# A-007 (1 Dec 2026): set by the frontend on a request the app makes on its
# own, with nobody at the keyboard -- a result page asking every minute
# whether its marks are in. Such a request is answered as usual, but it does
# not count as the person using the session, so a page left open on a shared
# computer still reaches the idle limit (session_service.py,
# IDLE_MINUTES_BY_ROLE: students, and teachers since NEW-A007-1). Sending it
# only ever shortens the sender's own session, so there is nothing to gain by
# forging it.
BACKGROUND_REQUEST_HEADER = "x-background-request"

# R6-1 (22 Dec 2026): the id of the person a page was opened for
# (frontend/lib/pagePerson.ts). One browser holds one session per role, so
# when a second teacher signs in on it, a page the first one left open used
# to carry on as the second: what one admin had typed was saved, and logged,
# under the other's name. Named, such a page is refused instead. It grants
# nothing (the cookie still decides who is asking), and a request that names
# nobody is answered as before.
PAGE_USER_HEADER = "x-page-user"
ANOTHER_PERSON_MESSAGE_BY_ROLE = {
    role: f"Another {who} has signed in to Krama in this browser since this page was opened. Sign in as yourself to carry on."
    for role, who in (
        ("STUDENT", "student"),
        ("TEACHER", "teacher"),
        ("ADMIN", "school admin"),
        ("SUPER_ADMIN", "Super Admin"),
    )
}

# Mandatory 2FA (2026-08-19 security hardening, Shailesh: "Yes, mandatory for
# both" for SUPER_ADMIN and ADMIN) -- these are the highest-value accounts
# (platform-wide or whole-school data access), so unlike TEACHER/STUDENT,
# they may not use the product at all until a second factor is enrolled.
MANDATORY_2FA_ROLES = {"ADMIN", "SUPER_ADMIN"}

# Paths a MANDATORY_2FA_ROLES user must still be able to reach even before
# they've enrolled -- otherwise there is no way for them (or the frontend) to
# ever get them into 2FA setup in the first place. Every other endpoint stays
# blocked for them until totp_enabled is true. Kept as an explicit allowlist
# (not a prefix check) so a new admin-only endpoint added later is blocked by
# default and has to be deliberately exempted, rather than accidentally
# reachable pre-setup.
TWO_FACTOR_SETUP_EXEMPT_PATHS = {
    "/api/auth/me",
    "/api/auth/logout",
    "/api/auth/logout-all-sessions",
    "/api/auth/2fa/setup",
    "/api/auth/2fa/enable",
    "/api/auth/change-password",
    "/api/auth/ping",
}

# A1 fix (30 Sep 2026 security/DPDP review): an admin-issued initial
# password is unguessable (see routes_roster.py), but it has still passed
# through other hands -- the admin who read it off the screen, the sheet it
# was exported to, a teacher who handed it to a student. It only stops being
# anyone else's once its owner replaces it, so until they do, the account can
# do nothing but that.
#
# Every role, since 3 Oct 2026. From 30 Sep until then this was ADMIN and
# SUPER_ADMIN only, because teachers and students had nowhere to comply:
# gating them would have locked every one of them out. They now have the
# sign-in page's own "Choose your own password" step and the
# /teacher/set-password and /student/set-password screens behind it
# (frontend/components/ChoosePassword.tsx), so the gate covers them too.
#
# One-time effect of that widening, on the deploy that carried it: a teacher
# or student who was signed in at that moment and had never replaced their
# issued password is asked to choose one on their next request. Nobody is
# signed out and nothing saved is lost, but a request made in that state is
# refused until they have -- so it shipped outside class hours.
MUST_CHANGE_PASSWORD_ROLES = {"ADMIN", "SUPER_ADMIN", "TEACHER", "STUDENT"}

# Same allowlist shape as TWO_FACTOR_SETUP_EXEMPT_PATHS, checked first (see
# below): a user who must change their password still needs to reach the
# endpoint that lets them do it, plus the same baseline set (me/logout/
# ping) the 2FA gate already exempts.
MUST_CHANGE_PASSWORD_EXEMPT_PATHS = {
    "/api/auth/me",
    "/api/auth/logout",
    "/api/auth/logout-all-sessions",
    "/api/auth/change-password",
    "/api/auth/ping",
}


def _as_aware_utc(value: datetime) -> datetime:
    """Normalize a DB-read timestamp to timezone-aware UTC, floored to whole
    seconds, before comparing it against a JWT's `iat`.

    Two independent precision mismatches were found and fixed here while
    testing the 2026-07-21 security audit Phase 2 force-logout feature:

    1. SQLite (used locally/in CI) silently drops tzinfo on read-back even
       for a DateTime(timezone=True) column populated with an aware UTC
       value -- every value this app ever writes to password_changed_at/
       session_invalidated_at is UTC, so a naive value read back is always
       implicitly UTC too. Comparing it against the always-aware
       `iat`-derived datetime without this normalization raises
       "can't compare offset-naive and offset-aware datetimes". Postgres
       (production) preserves tzinfo correctly, so this half of the fix is a
       no-op there, but it's applied unconditionally so correctness never
       depends on which database is running underneath it.
    2. A JWT's `iat` claim is a whole-number Unix timestamp (sub-second
       precision is truncated at encode time), but session_invalidated_at/
       password_changed_at are stored with microsecond precision. A user who
       force-logs-out and immediately re-authenticates in the same wall-clock
       second could get a brand new token whose truncated `iat` still
       compares as "before" the microsecond-precise revocation timestamp,
       incorrectly rejecting a token that was issued after the revocation in
       real time. Flooring to whole seconds here matches the JWT's own
       precision and removes the race entirely.
    """
    Aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return Aware.replace(microsecond=0)

def _update_user_activity(user_id: str):
    db = SessionLocal()
    try:
        db.execute(
            update(User).where(User.id == user_id).values(last_active_at=datetime.now(timezone.utc))
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.warning("Failed to update last_active_at for user %s", user_id, exc_info=True)
    finally:
        db.close()


def _touch_session_activity(session_id: str):
    db = SessionLocal()
    try:
        touch_session(db, session_id)
    except Exception:
        db.rollback()
        logger.warning("Failed to touch session %s", session_id, exc_info=True)
    finally:
        db.close()

def get_current_user(
    background_tasks: BackgroundTasks,
    request: Request,
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    # Two supported credential sources, checked in this order:
    #  1. Authorization: Bearer <token> -- unchanged from before. Kept alive
    #     deliberately for scripts/admin tooling/potential future non-browser
    #     clients that explicitly obtain and hold a token; it is not exposed
    #     to any web page's JS execution context, so it isn't the thing the
    #     2026-07-22 cookie migration is defending against.
    #  2. The httpOnly session cookie (see app/core/cookies.py) -- what the
    #     browser frontend uses as of this round. A request authenticated
    #     this way is subject to the CSRF check below, since the cookie is
    #     sent automatically by the browser and a bearer header is not.
    token = None
    used_cookie_auth = False
    if credentials is not None and credentials.scheme.lower() == "bearer":
        token = credentials.credentials
    if not token:
        token = read_session_token(request)
        used_cookie_auth = token is not None
    # For the few endpoints that answer a browser differently from a script
    # (change-password can keep a browser's session alive; it never hands a
    # script a token).
    request.state.used_cookie_auth = used_cookie_auth

    if not token:
        # A page that names its role and finds no session of that role:
        # signed out in another tab (Sign Out deletes the cookie), the
        # cookie ran out, or never signed in on this browser. True in each
        # case, and said per role (NEW-R3S1-1); admins share one sentence,
        # as the lock sentence does.
        api_error(401, "UNAUTHORIZED", NOT_SIGNED_IN_MESSAGE_BY_ROLE.get(named_role(request) or "", "Please sign in to continue."))

    payload = decode_token(token)
    if not payload:
        api_error(401, "UNAUTHORIZED", "Your session has expired. Please sign in again.")

    # Special-purpose tokens (e.g. the short-lived 2FA login-challenge token
    # issued mid-login, before the second factor is verified) carry a
    # "purpose" claim and must never be usable as a normal bearer token --
    # otherwise a leaked challenge token would grant full account access
    # without ever passing the second factor, defeating the point of 2FA.
    if payload.get("purpose"):
        api_error(401, "UNAUTHORIZED", "Your session has expired. Please sign in again.")

    # Slide the CSRF cookie's Max-Age forward on every cookie-authenticated
    # request (GET included), not just mutating ones -- otherwise it dies on
    # its own fixed schedule even while the session cookie below keeps
    # renewing indefinitely for an active user. See touch_csrf_cookie()'s
    # docstring for the full incident writeup.
    if used_cookie_auth:
        touch_csrf_cookie(request, response)

    # CSRF check (double-submit cookie pattern): only applies when the
    # cookie is doing the authenticating, and only for methods that change
    # state. A forged cross-site request can make the browser attach the
    # session cookie automatically, but the attacker's page cannot read
    # the separate, non-httpOnly CSRF cookie (blocked by same-origin
    # policy) to also produce a matching header -- so the two won't match.
    if used_cookie_auth and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        csrf_header = request.headers.get(CSRF_HEADER_NAME)
        csrf_cookies = csrf_cookie_values(request) or [c for c in [request.cookies.get(CSRF_COOKIE_NAME)] if c]
        # Any cookie the browser holds under this name may match (#241).
        header_matches = bool(csrf_header) and any(
            secrets.compare_digest(c.encode(), csrf_header.encode()) for c in csrf_cookies
        )
        if not header_matches:
            api_error(403, "CSRF_VALIDATION_FAILED", "We couldn't verify that request. Please refresh the page and try again.")

    user = db.get(User, payload.get("sub"))
    if not user:
        api_error(401, "UNAUTHORIZED", "Your session is no longer valid. Please sign in again.")
    if not user.is_active:
        # The caller holds a validly signed session for this exact account,
        # so saying it was deactivated tells them nothing they could not
        # already see by being signed out -- and tells the real owner who
        # can put it right.
        api_error(
            401,
            "UNAUTHORIZED",
            f"Your account has been deactivated. Please ask {who_can_help(user.role)} if you need it back.",
            # Signing in again cannot undo this: a page holding typed work
            # offers the copy instead (R3 review, lib/sessionHold.ts).
            {"signInAgain": False},
        )
    # Suspending a school ends its people's sessions at once (#211).
    from app.services.school_status import SUSPENDED_MESSAGE, school_is_suspended

    if school_is_suspended(db, user):
        api_error(401, "UNAUTHORIZED", SUSPENDED_MESSAGE, {"signInAgain": False})

    # Issued under a password that is no longer this account's (3 Oct 2026).
    # Exact, and independent of any clock: see password_fingerprint() in
    # core/security.py for the same-second cases the timestamp comparison
    # below cannot see. A token minted before the claim existed carries
    # none, and is judged by that comparison alone, as it always was.
    #
    # A plain comparison: the fingerprint is not a secret an attacker can
    # probe for -- presenting a claim at all takes a token this server
    # signed -- and compare_digest raises on text it cannot encode.
    token_password = payload.get("pwd")
    if token_password and token_password != password_fingerprint(user.password_hash):
        api_error(401, "UNAUTHORIZED", "Your password was changed, so this session has ended. Please sign in with your new password.")

    # NOTE: api_error() raises HTTPException, which is itself an Exception --
    # it must never be called from inside a `try/except Exception` block that
    # is meant to guard against malformed timestamp data, or the raised 401
    # gets silently swallowed and the check becomes dead code. This bit both
    # checks below during this Phase 2 round: the comparison is computed
    # inside try/except (protecting against bad data), but api_error() is
    # only ever called after the try block has already completed.
    iat = payload.get("iat")
    if iat and user.password_changed_at:
        IsStaleAfterPasswordChange = False
        try:
            IsStaleAfterPasswordChange = datetime.fromtimestamp(iat, tz=timezone.utc) < _as_aware_utc(user.password_changed_at)
        except Exception:
            IsStaleAfterPasswordChange = False
        if IsStaleAfterPasswordChange:
            api_error(401, "UNAUTHORIZED", PASSWORD_CHANGED_MESSAGE)

    # Lightweight session-revocation check (2026-07-21 security audit, Phase
    # 2): any token issued before a force-logout timestamp is rejected, the
    # same mechanism as the password-change check above. Lets an admin (or
    # the user themselves, via /api/auth/logout-all-sessions) kill every
    # active session on demand without requiring a password reset.
    if iat and user.session_invalidated_at:
        IsRevoked = False
        try:
            IsRevoked = datetime.fromtimestamp(iat, tz=timezone.utc) < _as_aware_utc(user.session_invalidated_at)
        except Exception:
            IsRevoked = False
        if IsRevoked:
            api_error(401, "UNAUTHORIZED", _all_sessions_ended_sentence(db, user))

    # Per-device session tracking (2026-08-19 security hardening, session
    # hygiene). "sid" is only present on tokens issued after this feature
    # shipped -- an older token with no sid simply skips this check and
    # falls back on the coarser session_invalidated_at mechanism above,
    # rather than being rejected outright. See session_service.py's module
    # docstring for the full rationale, including the per-role absolute
    # lifetime cap this also enforces.
    session_id = payload.get("sid")
    if session_id:
        if not is_session_valid(db, session_id, user.role):
            # Each role told why (R3-3): the cap, or a sign-out on purpose.
            if session_reached_lifetime(db, session_id, user.role):
                api_error(401, "UNAUTHORIZED", LIFETIME_MESSAGE_BY_ROLE.get(user.role, LIFETIME_MESSAGE_BY_ROLE["ADMIN"]))
            api_error(401, "UNAUTHORIZED", _signed_out_sentence(db, session_id, user))
        # A student's session with nothing done in it for half an hour (A-007),
        # a teacher's for two hours (NEW-A007-1). UNAUTHORIZED, the code every
        # page already treats as "signed out", so a page holding unsaved work
        # keeps it (keepPageOnSessionEnd) and the sign-in page shows the
        # role's sentence.
        if is_session_idle(db, session_id, user):
            api_error(401, "UNAUTHORIZED", IDLE_MESSAGE_BY_ROLE.get(user.role, STUDENT_IDLE_MESSAGE))

    # R6-1: the session is good, but it is not the session of the person this
    # page was opened for. After the checks above, so a session that is over
    # gives its own reason; before everything below, so a page left behind
    # neither marks the other person's session as used nor renews it. A 401,
    # which a page holding typed work already treats as "keep the page"
    # (frontend/lib/sessionHold.ts). `pageUserChanged` tells it which 401.
    page_user = request.headers.get(PAGE_USER_HEADER)
    if used_cookie_auth and page_user and page_user != user.id:
        api_error(
            401,
            "UNAUTHORIZED",
            ANOTHER_PERSON_MESSAGE_BY_ROLE.get(user.role, ANOTHER_PERSON_MESSAGE_BY_ROLE["ADMIN"]),
            {"pageUserChanged": True},
        )

    if session_id:
        request.state.session_id = session_id
        background = request.headers.get(BACKGROUND_REQUEST_HEADER) == "1"
        if not background and session_id not in active_sessions_cache:
            active_sessions_cache[session_id] = True
            background_tasks.add_task(_touch_session_activity, session_id)

    # Sliding session: a token more than halfway through its lifetime gets
    # transparently renewed via a response header. This is the permanent fix
    # for "student gets logged out mid-exam because their token happened to
    # expire while they were actively answering questions" -- every answer
    # save, every timer poll, every API call during an active session is a
    # chance to renew, so a genuinely active student can never hit a hard
    # expiry wall. A truly idle session (no requests at all for the back half
    # of the token's lifetime) still expires on schedule, same as before.
    # The frontend's axios response interceptor reads this header and swaps
    # the stored token automatically -- nothing changes for the student.
    exp = payload.get("exp")
    if exp:
        try:
            expires_at = datetime.fromtimestamp(exp, tz=timezone.utc)
            remaining_seconds = (expires_at - datetime.now(timezone.utc)).total_seconds()
            half_lifetime_seconds = (expire_minutes_for_role(user.role) * 60) / 2
            if 0 < remaining_seconds < half_lifetime_seconds:
                new_token = create_access_token(
                    user.id, user.role, session_id=session_id, password_hash=user.password_hash
                )
                # A10 fix (30 Sep 2026 review): this header used to be set
                # unconditionally, even for cookie-authenticated requests --
                # meaning an indefinitely-renewable raw token was handed to
                # page JS (and exposed cross-origin via CORS) for every
                # browser session, defeating the entire point of the
                # 2026-07-22 httpOnly cookie migration (any XSS could have
                # read it straight off the response). Bearer-header callers
                # (scripts, not browsers, so not subject to this risk) still
                # read it exactly as before. Cookie-authenticated browser
                # requests get ONLY a fresh Set-Cookie -- the browser applies
                # it to its cookie jar with no JS involved, so nothing is
                # lost by not also exposing it as a header.
                if used_cookie_auth:
                    set_session_cookie(response, user.role, new_token, request=request)
                else:
                    response.headers["X-New-Access-Token"] = new_token
        except Exception:
            # Best-effort sliding-session refresh: a failure here just means
            # this one request doesn't get a renewed token, not a security or
            # correctness issue (the existing token is still valid until its
            # own expiry). Logged so a *repeated* failure is actually visible
            # instead of silently invisible forever.
            logger.warning("Sliding-session token refresh failed for user %s", user.id, exc_info=True)

    # MAANG-Tier Live Tracking: Debounce via LRU memory cache, update DB in background
    if user.id not in active_users_cache:
        active_users_cache[user.id] = True
        background_tasks.add_task(_update_user_activity, user.id)

    # Forced password change (A1 fix, 30 Sep 2026 review). Checked before the
    # mandatory-2FA gate below -- a brand-new admin should replace their
    # default password first, then go on to set up 2FA, not the other way
    # around (setting up 2FA on a still-default password would let whoever
    # logs in first permanently lock out the real owner). Server-side, same
    # reasoning as the 2FA gate: a frontend-only redirect wouldn't stop a
    # direct API call.
    if (
        user.role in MUST_CHANGE_PASSWORD_ROLES
        and user.must_change_password
        and request.url.path not in MUST_CHANGE_PASSWORD_EXEMPT_PATHS
    ):
        api_error(
            403,
            "PASSWORD_CHANGE_REQUIRED",
            "Choose a new password to continue.",
        )

    # Mandatory 2FA enforcement (2026-08-19 security hardening). Checked last
    # -- everything above (token validity, revocation, password-change
    # staleness) still applies first -- so a request that's actually
    # unauthenticated or already invalid gets the correct 401 rather than
    # this more specific error masking it. Server-side, not just a frontend
    # redirect: relying on the UI alone would only stop a browser that
    # cooperates, not a direct API call.
    if (
        user.role in MANDATORY_2FA_ROLES
        and not user.totp_enabled
        and request.url.path not in TWO_FACTOR_SETUP_EXEMPT_PATHS
    ):
        api_error(
            403,
            "TWO_FACTOR_SETUP_REQUIRED",
            "Set up two-factor authentication to continue.",
        )

    return user


def get_current_session_id(request: Request, _: User = Depends(get_current_user)) -> str | None:
    """The current request's session id (JWT "sid" claim), stashed onto
    request.state by get_current_user above. None for a pre-feature token
    that never had one -- callers (the sessions list/revoke endpoints) treat
    that as "can't identify which row is this device," not an error."""
    return getattr(request.state, "session_id", None)


def require_roles(*roles: str):
    def dependency(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            api_error(403, "FORBIDDEN", "You don't have permission to do that.")
        return user
    return dependency


def get_current_student(
    user: User = Depends(require_roles("STUDENT")),
    db: Session = Depends(get_db),
) -> Student:
    student = db.query(Student).filter(Student.user_id == user.id).first()
    if not student:
        api_error(404, "NOT_FOUND", "Your student profile isn't set up yet. Please ask your teacher or school admin.")
    # Defensive second check, mirroring get_current_teacher() below. student.is_active
    # and the underlying user.is_active are kept in sync by every admin endpoint that
    # currently deactivates a student, so this doesn't fire under normal operation --
    # it exists so a future code path (bulk import, a data-repair script, a new admin
    # feature) can never silently desync the two and leave a "deactivated" student with
    # working login access with nobody the wiser.
    if not student.is_active:
        api_error(403, "ACCOUNT_INACTIVE", "Your account is inactive. Please ask your teacher or school admin to reactivate it.")
    return student


def get_current_teacher(
    user: User = Depends(require_roles("TEACHER")),
    db: Session = Depends(get_db),
) -> Teacher:
    teacher = db.query(Teacher).filter(Teacher.user_id == user.id).first()
    if not teacher:
        api_error(404, "NOT_FOUND", "Your teacher profile isn't set up yet. Please ask your school admin.")
    if not teacher.is_active:
        api_error(403, "ACCOUNT_INACTIVE", "Your account is inactive. Please ask your school admin to reactivate it.")
    return teacher
