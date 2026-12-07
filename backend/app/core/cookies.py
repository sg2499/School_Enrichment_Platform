"""httpOnly session cookies + double-submit CSRF token.

Retained from MathPath's app/core/cookies.py (Phase 0 audit, "Retain
as-is" bucket), cookie names renamed from mp_* to se_* only.

Raw JWT access tokens are never put in frontend localStorage (readable by
any XSS payload) -- this only works because the browser treats the cookie
as first-party. Two ways that holds: the app's pages and this API share one
site (krama.zetta-metrics.com and api.krama.zetta-metrics.com, #213, with
COOKIE_DOMAIN set to the parent -- see cookie_domain_for() below), or the
frontend proxies /api/* through its own domain (frontend/next.config.mjs's
rewrites(), the arrangement before #213, still the one in local
development). Never point these cookies at a different site.

Multi-role sessions: a user can be logged into super-admin/admin/teacher/
student simultaneously in different browser tabs. A single shared cookie
name would break that -- one login would silently kick out the others.
Instead each role gets its own cookie name, scoped to Path=/api so all of
them ride along on every API request, and the frontend sends a non-secret
X-Auth-Role header (read_session_token() below) telling the backend which
one applies to a given request. Tampering with that header client-side
gains nothing -- it only *selects* which cookie to check, it never
substitutes for one; the actual authorization is always the cookie's JWT
value. A request that names a role is answered from that role's cookie
only (NEW-R3S1-1, 7 Dec 2026; see _COOKIES_FOR_NAMED_ROLE).

ADMIN and SUPER_ADMIN used to share "se_admin_sess" (both are, loosely,
"an admin"). That was wrong for the multi-tab case: logging into one
silently overwrote the other's cookie in the same browser, since cookies
aren't tab-scoped -- there's only ever one value for a given cookie name
per browser, no matter how many tabs are open. Split 18 Aug 2026 into
their own cookie names so a platform operator (SUPER_ADMIN) and a school
admin can both stay signed in at once, in separate tabs, for testing.
"""
import secrets

from fastapi import Request, Response

from app.core.config import ACCESS_TOKEN_EXPIRE_MINUTES, COOKIE_DOMAIN, COOKIE_SECURE

SESSION_COOKIE_NAMES = {
    "ADMIN": "se_admin_sess",
    "SUPER_ADMIN": "se_super_admin_sess",
    "TEACHER": "se_teacher_sess",
    "STUDENT": "se_student_sess",
}
CSRF_COOKIE_NAME = "se_csrf"
CSRF_HEADER_NAME = "x-csrf-token"
ROLE_HEADER_NAME = "x-auth-role"
SESSION_COOKIE_PATH = "/api"
_COOKIE_MAX_AGE_SECONDS = ACCESS_TOKEN_EXPIRE_MINUTES * 60


def _cookie_name_for_role(role: str) -> str:
    return SESSION_COOKIE_NAMES.get((role or "").upper(), SESSION_COOKIE_NAMES["STUDENT"])


def _request_host(request: Request) -> str:
    return (request.headers.get("host") or "").split(":")[0].strip().lower().rstrip(".")


def cookie_domain_for(request: Request) -> str | None:
    """The Domain a cookie set in answer to this request carries (#213).

    COOKIE_DOMAIN, when the request came in on an address under it (the
    browser calling api.krama.zetta-metrics.com directly): the cookie is then
    for krama.zetta-metrics.com and everything under it, so the app's own
    pages can read the CSRF cookie and the API receives both. Otherwise None,
    a host-only cookie, exactly as before #213: the onrender.com address that
    Vercel's rewrite calls, and local development. A browser refuses a cookie
    whose Domain does not cover the address that set it, which is why this
    follows the request's address rather than always applying.

    Setting and clearing use the same answer for the same address, so a
    cookie is always cleared with the Domain it was set with.
    """
    if not COOKIE_DOMAIN:
        return None
    host = _request_host(request)
    if host == COOKIE_DOMAIN or host.endswith("." + COOKIE_DOMAIN):
        return COOKIE_DOMAIN
    return None


def set_session_cookie(response: Response, role: str, token: str, *, request: Request) -> None:
    response.set_cookie(
        key=_cookie_name_for_role(role),
        value=token,
        max_age=_COOKIE_MAX_AGE_SECONDS,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        path=SESSION_COOKIE_PATH,
        domain=cookie_domain_for(request),
    )


def set_csrf_cookie(response: Response, *, request: Request) -> str:
    """Issue the double-submit CSRF cookie. Deliberately NOT httpOnly -- the
    frontend reads its value and echoes it back as the X-CSRF-Token header
    on every mutating request. A cross-site page can make the browser send
    the session cookie automatically, but it cannot read this cookie's
    value (blocked by same-origin policy) to also produce a matching
    header, so get_current_user() rejects the forged request.
    """
    token = secrets.token_urlsafe(32)
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=token,
        max_age=_COOKIE_MAX_AGE_SECONDS,
        httponly=False,
        secure=COOKIE_SECURE,
        samesite="lax",
        path="/",
        domain=cookie_domain_for(request),
    )
    return token


def touch_csrf_cookie(request: Request, response: Response) -> None:
    """Keep the CSRF cookie alive for as long as the session itself is
    active, re-issuing it (same value, fresh Max-Age) on every
    cookie-authenticated request rather than letting it die on a fixed
    schedule while the session cookie keeps sliding forward indefinitely.

    If the session cookie is there and the CSRF cookie is not, a new one is
    issued (3 Oct 2026). That state is easy to reach: the CSRF cookie is one
    cookie shared by every role signed in on a browser, and signing out of
    any one role deletes it (routes_auth.py, /logout) -- so with a teacher
    and an admin signed in side by side, signing the teacher out left the
    admin tab unable to change anything, with a message telling them to
    refresh that a refresh did not cure: this function returned early when
    the cookie was absent, so nothing but signing in again ever replaced it.
    Now the next authenticated request of any kind does -- the page load a
    refresh makes, or the frontend's own automatic recovery (lib/api.ts).

    This gives a forged cross-site request nothing. The cookie is only ever
    set on a response, which the attacker's page cannot read, and a request
    that arrives without the matching X-CSRF-Token header is still refused
    by the check that follows this call in get_current_user(). (A header
    set on `response` here does not survive that refusal anyway: FastAPI
    drops it when an exception produces the response.)
    """
    existing = request.cookies.get(CSRF_COOKIE_NAME)
    if not existing:
        set_csrf_cookie(response, request=request)
        return
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=existing,
        max_age=_COOKIE_MAX_AGE_SECONDS,
        httponly=False,
        secure=COOKIE_SECURE,
        samesite="lax",
        path="/",
        domain=cookie_domain_for(request),
    )


def clear_session_cookie(response: Response, role: str, *, request: Request) -> None:
    response.delete_cookie(_cookie_name_for_role(role), path=SESSION_COOKIE_PATH, domain=cookie_domain_for(request))


def clear_csrf_cookie(response: Response, *, request: Request) -> None:
    response.delete_cookie(CSRF_COOKIE_NAME, path="/", domain=cookie_domain_for(request))


def clear_all_session_cookies(response: Response, *, request: Request) -> None:
    for cookie_name in set(SESSION_COOKIE_NAMES.values()):
        response.delete_cookie(cookie_name, path=SESSION_COOKIE_PATH, domain=cookie_domain_for(request))
    clear_csrf_cookie(response, request=request)


def csrf_cookie_values(request: Request) -> list[str]:
    """Every se_csrf value the browser sent, not just one (#241).

    A browser can hold two cookies of the same name for one site: one set for
    krama.zetta-metrics.com and everything under it (the API's own direct
    answers) and one for krama.zetta-metrics.com alone (any answer that came
    back through the app's own address). Starlette keeps only one of them,
    and not necessarily the one the page read, so a student could be refused
    with "We couldn't verify that request" while signed in and doing nothing
    wrong. The double-submit check only needs the header to equal a cookie
    the browser really holds, so it accepts any of them. A forged cross-site
    request still cannot read any of these values.
    """
    values: list[str] = []
    for raw in request.headers.getlist("cookie"):
        for part in raw.split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name == CSRF_COOKIE_NAME and value:
                values.append(value.strip('"'))
    return values


# Which cookie a page that names its role is answered from (NEW-R3S1-1,
# 7 Dec 2026): its own role's, and no other. When a teacher signed out in
# one tab while the school admin was signed in on the same browser, the
# teacher's other pages carried on as the admin (live, 7 Dec); a school
# admin's page likewise carried on as the Super Admin. A fresh /admin tab
# works out which admin it is before it names one (lib/adminVariant.ts).
_COOKIES_FOR_NAMED_ROLE = {
    "ADMIN": ("se_admin_sess",),
    "SUPER_ADMIN": ("se_super_admin_sess",),
    "TEACHER": ("se_teacher_sess",),
    "STUDENT": ("se_student_sess",),
}


def named_role(request: Request) -> str | None:
    """The role the page names in X-Auth-Role, if it is one of the four."""
    role_hint = (request.headers.get(ROLE_HEADER_NAME) or "").upper()
    return role_hint if role_hint in _COOKIES_FOR_NAMED_ROLE else None


def read_session_token(request: Request) -> str | None:
    role_hint = named_role(request)
    if role_hint:
        for cookie_name in _COOKIES_FOR_NAMED_ROLE[role_hint]:
            token = request.cookies.get(cookie_name)
            if token:
                return token
        return None

    # No role named (a script, a direct download link): fall back to
    # whichever session cookie does exist, so a single-role session never
    # breaks just because a caller sent no header.
    for cookie_name in dict.fromkeys(SESSION_COOKIE_NAMES.values()):
        token = request.cookies.get(cookie_name)
        if token:
            return token
    return None
