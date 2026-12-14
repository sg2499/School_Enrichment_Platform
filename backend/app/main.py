"""Krama backend entrypoint.

Retained from MathPath's app/main.py (Phase 0 audit, "Retain as-is"
bucket): CORS setup, the security-headers middleware, the global exception
handler that never leaks stack traces, and slowapi rate limiting -- all
framework-level hardening, none of it Abacus-specific.

Deliberately NOT carried over: the ~15 `ensure_*` ad-hoc schema-patching
calls and the six unconditional Abacus curriculum seed calls (YLM/MM/IM/
PM/PM-L2/PM-L3/PM-L4/BM) that used to run on every startup. Schema changes
here go through Alembic migrations (see backend/alembic/, and render.yaml's
build command) instead of runtime ALTER-TABLE patching -- a deliberate
process improvement, not an oversight: ad-hoc patching is exactly the kind
of shortcut ENGINEERING_OPERATING_SYSTEM.md's branch-protection rule
("no admin-bypass") exists to prevent elsewhere in the pipeline, so it
doesn't belong in the schema layer either.
"""
import logging
import re

import sentry_sdk
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.middleware import SlowAPIMiddleware

from app.api.routes_analytics import router as analytics_router
from app.api.routes_assessment import router as assessment_router
from app.api.routes_attachments import router as attachments_router
from app.api.routes_attachments import student_papers_router as attachments_papers_router
from app.api.routes_auth import router as auth_router
from app.api.routes_curriculum_admin import router as curriculum_admin_router
from app.api.routes_health import router as health_router
from app.api.routes_learning import router as learning_router
from app.api.routes_mock_papers import router as mock_papers_router
from app.api.routes_mock_papers import student_router as my_papers_router
from app.api.routes_overviews import router as overviews_router
from app.api.routes_marking_gap import router as marking_gap_router
from app.api.routes_practice_tracker import router as practice_tracker_router
from app.api.routes_question_patterns import router as question_patterns_router
from app.api.routes_report_cards import router as report_cards_router
from app.api.routes_roster import router as roster_router
from app.api.routes_school_logo import router as school_logo_router
from app.api.routes_schools_admin import router as schools_admin_router
from app.api.routes_teacher_assignments import router as teacher_assignments_router
from app.api.routes_weekly_reports import router as weekly_reports_router
from app.core.brand import PRODUCT_NAME
from app.core.config import FRONTEND_EXTRA_ORIGINS, FRONTEND_URL, IS_PRODUCTION, SENTRY_DSN
from app.core.error_handling import (
    REQUEST_ID_HEADER,
    SECURITY_HEADERS,
    RequestIdMiddleware,
    install_error_handling,
    scrub_row_values,
)
from app.core.rate_limit import limiter
from app.services import attachment_service

logger = logging.getLogger("school_enrichment")

# A5 fix (30 Sep 2026 security/DPDP review): verified against the pinned SDK
# (sentry-sdk 2.68.0) that the Starlette integration attaches the raw
# request body to events regardless of send_default_pii, and the default
# scrubber only matches exact key names -- currentPassword/newPassword/
# challengeToken/the TOTP code all passed through unscrubbed, and the
# X-Platform-Key operator secret wasn't covered by the header filter either.
_SENTRY_DENYLIST_FIELDS = [
    "password", "currentpassword", "newpassword", "challengetoken", "code",
    "secret", "totp_secret", "totp_pending_secret", "totp_backup_codes_json",
    "authorization", "x-platform-key", "csrf",
    # The names passwords travel under inside the roster code (3 Oct 2026):
    # captured stack frames carry local variables, and a crash in the middle
    # of a bulk import would otherwise report the passwords it was holding
    # -- including ones a school typed into its sheet and will upload again.
    "chosen_password", "initial_password", "initialpassword", "temporary_password",
    "temporarypassword", "password_hash", "newpassword", "currentpassword",
]


def _sentry_before_send(event, hint):
    """Belt-and-suspenders on top of max_request_body_size='never' and
    EventScrubber below: strip any request body/headers/cookies that made it
    onto the event anyway, so a future SDK change or an unanticipated event
    shape can't reintroduce a leak silently."""
    # A-038, 25 Nov 2026: the exception's own message. On a database error
    # it carries the failing row -- Postgres's DETAIL line names the value,
    # and that is the message Sentry shows as the issue title. The scrubber
    # above works on field NAMES and cannot see inside a message string, so
    # this is the only place it can be taken out before the event leaves.
    exception = event.get("exception")
    if isinstance(exception, dict):
        for entry in exception.get("values") or []:
            if isinstance(entry, dict) and isinstance(entry.get("value"), str):
                entry["value"] = scrub_row_values(entry["value"])
    for key in ("message", "logentry"):
        value = event.get(key)
        if isinstance(value, str):
            event[key] = scrub_row_values(value)
        elif isinstance(value, dict) and isinstance(value.get("message"), str):
            value["message"] = scrub_row_values(value["message"])

    request_data = event.get("request")
    if isinstance(request_data, dict):
        request_data.pop("data", None)
        request_data.pop("cookies", None)
        headers = request_data.get("headers")
        if isinstance(headers, dict):
            for key in list(headers):
                if key.lower() in {"authorization", "cookie", "x-platform-key"}:
                    headers.pop(key, None)
    return event


if SENTRY_DSN:
    from sentry_sdk.scrubber import DEFAULT_DENYLIST, EventScrubber

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        # Never attach the raw request body -- the Starlette integration
        # otherwise does this regardless of send_default_pii.
        max_request_body_size="never",
        send_default_pii=False,
        before_send=_sentry_before_send,
        event_scrubber=EventScrubber(denylist=DEFAULT_DENYLIST + _SENTRY_DENYLIST_FIELDS, recursive=True),
        # Stack frames are reported without their local variables (3 Oct
        # 2026). The scrubber above works by NAME, and names are not where
        # the passwords were: a crash in a bulk import reported `raw` -- the
        # whole uploaded sheet as bytes, every password in it -- and a crash
        # in change-password reported the request model's repr, both
        # passwords inside. No list of names covers a repr or a byte string.
        # The stack trace, the request path and the reference are what a
        # crash is debugged from; the variables were never worth this.
        include_local_variables=False,
        # Lowered from 1.0 (100% of requests traced/profiled) -- that default
        # was never a deliberate choice for this app's volume, and a lower
        # sample rate is standard practice once a project is not just being
        # bootstrapped. Errors are always captured regardless of this rate;
        # this only affects performance-tracing/profiling volume.
        traces_sample_rate=0.1,
        profiles_sample_rate=0.1,
    )

app = FastAPI(title=f"{PRODUCT_NAME} API", version="0.1.0")

app.state.limiter = limiter
# Every failure -- api_error(), an unknown route, a malformed request, a rate
# limit, a crash -- leaves in one envelope, with a reference the person can
# quote. See app/core/error_handling.py for what each used to look like.
install_error_handling(app)
# A8 fix (30 Sep 2026 review): rate_limit.py's default_limits ("200/minute")
# never actually applied to anything -- slowapi only enforces limits on
# routes that install this middleware; without it, only the handful of
# routes carrying an explicit @limiter.limit(...) decorator were ever
# limited at all, and everything else (notably
# /2fa/backup-codes/regenerate, since fixed with its own decorator -- see
# routes_auth.py) had no limit whatsoever.
app.add_middleware(SlowAPIMiddleware)

# A14 fix: localhost:3000 stayed in the production CORS allow-list
# unconditionally. Harmless in the sense that allow_origins is a fixed,
# server-side list (not reflected from the request), but there is no reason
# for a deployed backend to trust a local dev origin at all -- dev-only.
# #213: since the browser calls this API directly (api.krama.zetta-metrics.com
# from krama.zetta-metrics.com), CORS is no longer a formality: these are the
# only pages allowed to make credentialed requests. FRONTEND_URL plus any
# exact extra origins (FRONTEND_EXTRA_ORIGINS), never a wildcard.
def cors_allowed_origins(frontend_url: str, extra_origins: list[str], is_production: bool) -> list[str]:
    """The exact origins allowed to make credentialed requests (pinned by
    tests in A-031, Phase 3): FRONTEND_URL, then any extras, in order and
    without repeats; localhost only outside production."""
    origins = list(dict.fromkeys([frontend_url.rstrip("/"), *extra_origins]))
    if not is_production:
        origins.append("http://localhost:3000")
    return origins


# NEW-A024-1 (Phase 4 Batch 5): registered before CORSMiddleware, so it sits
# inside it (Starlette runs middleware in reverse order of registration): its
# 413 now leaves through CORS and the security headers, and a browser on the
# frontend's origin can read the sentence instead of reporting a network
# failure. It still runs before SlowAPI and before any route reads the body.
#
# Uploads (#202 review): a request body is read in full before any route,
# sign-in check or rate limit runs, so an oversized one is refused here from
# its declared length, before it is read. The routes' own limits are lower.
# (The profile-photo upload keeps its own answer for now: its tests and
# its copy expect the route's 2 MB message.)
_UPLOAD_PATHS = ("/api/school-settings/logo",)
_UPLOAD_MAX_BYTES = 4_000_000

# A child's PDF on an answer (A-024, Phase 3 Group 4): the two upload routes
# take the same gate, set a little above the per-file limit to leave room for
# the form's own framing. The routes still read no more than the limit from an
# upload that declares no length, and refuse a larger file in words.
_ANSWER_UPLOAD_PATH = re.compile(r"^/api/(learning/attempts|my-papers)/[^/]+/answers/[^/]+/attachment$")
_ANSWER_UPLOAD_MAX_BYTES = attachment_service.MAX_BYTES + 1024 * 1024


def _too_large(message: str) -> JSONResponse:
    return JSONResponse(
        status_code=413,
        content={"detail": {"code": "PAYLOAD_TOO_LARGE", "message": message, "details": {}}},
    )


@app.middleware("http")
async def refuse_oversized_uploads(request: Request, call_next):
    if request.method in ("POST", "PUT"):
        path = request.url.path
        if path in _UPLOAD_PATHS:
            limit, message = _UPLOAD_MAX_BYTES, "That file is too large to upload. Please choose one under 3 MB."
        elif _ANSWER_UPLOAD_PATH.match(path):
            limit, message = _ANSWER_UPLOAD_MAX_BYTES, attachment_service.TOO_BIG
        else:
            return await call_next(request)
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > limit):
            return _too_large(message)
    return await call_next(request)


_cors_origins = cors_allowed_origins(FRONTEND_URL, FRONTEND_EXTRA_ORIGINS, IS_PRODUCTION)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # The reference on every response (see RequestIdMiddleware). The browser
    # frontend reaches this API same-origin through Vercel's rewrite and can
    # read any header already; this is for a cross-origin caller, where an
    # unlisted header is invisible to JS. It identifies one request and
    # grants nothing.
    # Retry-After (#213): read by the frontend's automatic retry when a
    # request is turned away for coming too fast, now that the frontend is a
    # cross-origin caller.
    expose_headers=[REQUEST_ID_HEADER, "Retry-After"],
    # A10 fix (30 Sep 2026 review): X-New-Access-Token used to be exposed
    # here so browser JS could read the sliding-session renewal off the
    # response -- but the browser frontend is entirely cookie-authenticated
    # (see dependencies.py's get_current_user(), which now only ever sets
    # this header for Bearer-token requests, never cookie-auth ones). A
    # Bearer-token caller is a script, not a browser page, so it isn't
    # subject to CORS's header-visibility restriction in the first place --
    # nothing legitimate needs this exposed, and leaving it exposed meant
    # any XSS could read an indefinitely-renewable raw token straight off
    # the response.
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    """Baseline security headers on every response.

    This is a JSON API backend with no server-rendered HTML pages of its
    own, so a locked-down CSP and framing policy carry no functional risk
    here -- they just close off classes of attack (clickjacking, MIME
    sniffing, cross-origin framing) that an absent policy would leave open.
    """
    response = await call_next(request)
    for header, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)
    return response


# Added last so it is the outermost of this app's middleware: a response
# produced by any layer inside it -- a CORS preflight, a rate limit answered
# by SlowAPIMiddleware before the route ever runs -- still leaves with its
# reference. (Starlette runs middleware in reverse order of registration.)
app.add_middleware(RequestIdMiddleware)


app.include_router(health_router)
app.include_router(auth_router)
app.include_router(curriculum_admin_router)
app.include_router(roster_router)
app.include_router(learning_router)
app.include_router(practice_tracker_router)
app.include_router(teacher_assignments_router)
app.include_router(assessment_router)
app.include_router(report_cards_router)
app.include_router(weekly_reports_router)
app.include_router(school_logo_router)
app.include_router(schools_admin_router)
app.include_router(analytics_router)
app.include_router(question_patterns_router)
app.include_router(mock_papers_router)
app.include_router(my_papers_router)
app.include_router(attachments_router)
app.include_router(attachments_papers_router)
app.include_router(overviews_router)
app.include_router(marking_gap_router)
