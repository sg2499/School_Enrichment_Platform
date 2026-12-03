import os

from dotenv import load_dotenv

load_dotenv()

# --- Core --------------------------------------------------------------
# Retained as-is from MathPath's app/core/config.py (Phase 0 audit,
# "Retain as-is" bucket) -- generic auth/session/DB settings, nothing
# Abacus-specific. Stripped: SMTP/email config (deferred per
# ENGINEERING_OPERATING_SYSTEM.md Section 2, not wired to anything yet)
# and the "Phase 8.8 assessment readiness bypass" flags, which were
# MathPath's own in-flight testing scaffolding for a feature School
# Enrichment doesn't have yet.
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./school_enrichment.db")
# Name the driver the app installs (psycopg2-binary) instead of leaving it
# to SQLAlchemy's default for a bare "postgresql://" URL, which is what
# Render supplies. SQLAlchemy 2.1 changes that default to psycopg (v3),
# which isn't installed, so the next upgrade would fail at the build's
# `alembic upgrade head` (found testing the Dependabot batch, 22 Oct 2026).
# Under 2.0 this names the driver it already uses, so nothing changes now.
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = "postgresql+psycopg2://" + DATABASE_URL[len("postgresql://"):]

# A14 fix (30 Sep 2026 review): distinguishes a real deployment from local
# dev/CI so main.py can gate the localhost CORS origin and the SECRET_KEY
# startup guard below to dev-only, without a separate env var for each.
# Render's own environment doesn't set this, so it defaults to "production"
# -- the safe-by-default direction (a forgotten env var means the stricter
# checks stay ON, not OFF). Local dev/CI must set ENVIRONMENT=development
# explicitly (see .env.example / CI workflow).
ENVIRONMENT = os.getenv("ENVIRONMENT", "production")
IS_PRODUCTION = ENVIRONMENT.lower() == "production"

_DEFAULT_SECRET_KEY = "dev-secret-change-me"
SECRET_KEY = os.getenv("SECRET_KEY", _DEFAULT_SECRET_KEY)

# A13 fix: fail closed instead of silently signing every JWT in production
# with a value that's sitting in plain sight in this file's own git history.
# Render always generates a real SECRET_KEY (render.yaml: generateValue:
# true), so this should never actually fire there -- it exists purely so a
# misconfigured deploy (env var missing/blank) refuses to boot instead of
# quietly issuing forgeable tokens.
if IS_PRODUCTION and SECRET_KEY == _DEFAULT_SECRET_KEY:
    raise RuntimeError(
        "SECRET_KEY is not set (falling back to the public default). Refusing to start in production -- "
        "set a real SECRET_KEY, or set ENVIRONMENT=development if this really is a local/dev run."
    )

# --- TOTP secret encryption at rest (1 Oct 2026, A6 review remainder) -----
# users.totp_secret / users.totp_pending_secret hold each enrolled admin's
# TOTP shared secret -- a DB leak used to hand an attacker the second factor
# too. They are now Fernet-encrypted (app/core/totp_crypto.py, wired in on
# the User model) with this key.
#
# Format: one or more Fernet keys, comma-separated. Each is exactly what
# `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
# prints: 32 random bytes, url-safe base64 (44 characters ending in "=").
# The FIRST key encrypts; every key is tried when decrypting, so a key can
# be rotated by prepending a new one and keeping the old one listed until
# every stored secret has been re-encrypted under the new key.
#
# Losing this key is not like losing SECRET_KEY: every stored secret becomes
# undecryptable and every 2FA-enrolled account fails at its TOTP step until
# its 2FA is reset at the DB level. Back it up wherever SECRET_KEY-level
# secrets are kept.
#
# Same fail-closed rule as SECRET_KEY above (A13): production refuses to
# boot -- and, since render.yaml runs `alembic upgrade head` in the build,
# refuses to migrate -- on a missing, blank or dev-default key. Local dev/CI
# (ENVIRONMENT=development) falls back to the public dev key below, which is
# in git history and so protects nothing.
_DEV_TOTP_ENCRYPTION_KEY = "_KNNgPl5NmwVpSsw_RdfuTMyvtNyi4qIx9J3qzmKvK0="
_configured_totp_key = (os.getenv("TOTP_ENCRYPTION_KEY") or "").strip()
TOTP_ENCRYPTION_KEYS = [
    key.strip() for key in (_configured_totp_key or _DEV_TOTP_ENCRYPTION_KEY).split(",") if key.strip()
]

if IS_PRODUCTION and (not _configured_totp_key or _DEV_TOTP_ENCRYPTION_KEY in TOTP_ENCRYPTION_KEYS):
    raise RuntimeError(
        "TOTP_ENCRYPTION_KEY is not set (or is the public dev default). Refusing to start in production -- "
        "set it to a Fernet key (see backend/.env.example for how to generate one), or set "
        "ENVIRONMENT=development if this really is a local/dev run."
    )
if not TOTP_ENCRYPTION_KEYS:
    raise RuntimeError("TOTP_ENCRYPTION_KEY contains no keys.")


def _validate_fernet_keys(keys: list[str]) -> None:
    # Checked at import (boot and every alembic run) rather than on first
    # 2FA use, so a malformed key fails the deploy instead of the first
    # admin's login. The key values themselves never go into the message.
    from cryptography.fernet import Fernet

    for position, key in enumerate(keys, start=1):
        try:
            Fernet(key)
        except (ValueError, TypeError):  # bad base64 (binascii.Error is a ValueError) / wrong length
            raise RuntimeError(
                f"TOTP_ENCRYPTION_KEY entry #{position} is not a valid Fernet key (expected 32 url-safe "
                "base64-encoded bytes, as printed by Fernet.generate_key())."
            ) from None


_validate_fernet_keys(TOTP_ENCRYPTION_KEYS)

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "1440"))

# httpOnly session cookies must be Secure in production (Render + Vercel are
# both HTTPS-only). Local dev over plain http://localhost needs this off --
# set COOKIE_SECURE=false in backend/.env for local development only, never
# in a deployed environment.
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "true").lower() == "true"

FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:3000")

# --- Uploaded work: the limits (A-009, Phase 3 Group 4, 3 Dec 2026) --------
# A child's PDF on an answer is kept in Postgres (app/services/file_storage.py),
# so these keep one child, or one school, from filling the database. In
# megabytes, his D7 call: 10 a file, 50 a student, 500 a school. The student
# and school figures are totals over everything ever uploaded (files lock at
# hand-in and there is no retention rule yet, NEW-P3-3), so the remedy for a
# school that reaches its limit is raising the setting here on Render, which
# needs no release. A missing, blank or non-positive value keeps the default.


def _megabytes(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


UPLOAD_MAX_FILE_MB = _megabytes("UPLOAD_MAX_FILE_MB", 10)
UPLOAD_STUDENT_BUDGET_MB = _megabytes("UPLOAD_STUDENT_BUDGET_MB", 50)
UPLOAD_SCHOOL_BUDGET_MB = _megabytes("UPLOAD_SCHOOL_BUDGET_MB", 500)

SENTRY_DSN = os.getenv("SENTRY_DSN")

# Krama's own addresses (#213, 3 Nov 2026). The app is served from
# krama.zetta-metrics.com and the browser calls this API directly at
# api.krama.zetta-metrics.com, instead of through Vercel's rewrite. Through
# the rewrite every school's requests reached Render from Vercel's shared
# servers, and Render's front door turned some away as "Too Many Requests"
# before they ever got here -- the sign-in error seen on 3 Nov.
#
# COOKIE_DOMAIN: set to the shared parent of the two addresses
# ("krama.zetta-metrics.com"). A request that arrives on an address under it
# gets its cookies issued for that parent, so the app's pages (which read the
# CSRF cookie) and this API (which reads both) see the same cookies. Both
# addresses are one site, so SameSite=Lax still applies. A request on any
# other address (the onrender.com one Vercel's rewrite still uses) gets
# cookies for its own address exactly as before, so nothing changes for it.
# Unset (local development, and production until the addresses are live):
# no change at all.
COOKIE_DOMAIN = (os.getenv("COOKIE_DOMAIN") or "").strip().lstrip(".").lower() or None

# Any further browser origins allowed to call this API with credentials,
# comma-separated, besides FRONTEND_URL (e.g. the old vercel.app address
# during the move). Exact origins only: never a wildcard.
FRONTEND_EXTRA_ORIGINS = [
    o.strip().rstrip("/") for o in (os.getenv("FRONTEND_EXTRA_ORIGINS") or "").split(",") if o.strip()
]

# Permanent operator-only credential for POST /api/platform/schools (see
# routes_platform.py) -- the one endpoint that must work before any admin
# account exists to log in with, since account creation is otherwise
# admin-gated. Not a per-user secret and not one-time: whoever operates the
# platform (Shailesh, or the hosting team later) holds this and calls the
# endpoint each time a new school is onboarded. Unset by default so a
# deployment with no key configured fails closed instead of silently open.
PLATFORM_OPERATOR_KEY = os.getenv("PLATFORM_OPERATOR_KEY")
