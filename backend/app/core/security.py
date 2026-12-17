"""Password hashing, JWT issuance, and the two-factor challenge-token pattern.

Retained as-is from MathPath's app/core/security.py (Phase 0 audit, "Retain
as-is" bucket) -- this is generic auth mechanics with no Abacus-specific
logic anywhere in it.
"""
import hashlib
import hmac
import re
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import jwt
from passlib.context import CryptContext
from passlib.hash import bcrypt as _bcrypt

from app.core.config import ACCESS_TOKEN_EXPIRE_MINUTES, ALGORITHM, SECRET_KEY

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


# ---------------------------------------------------------------------------
# One full-cost password check at a time (Phase 6 Batch 2, NEW-P6-1, P6-D1).
#
# Measured on 16 Dec 2026 with the production start command held to the free
# plan's 0.15 CPU: forty children signing in at once ran forty bcrypt checks
# side by side in the worker's forty threads. They shared the CPU, so every
# child waited as long as the last; the 31st onward ran out of database
# connections and got a 500; and in one run the event loop missed gunicorn's
# 30 s heartbeat and the worker was killed with every request in it. The
# health check took 46 s.
#
# Through this gate the checks run one after another, in roughly the order
# they arrived. The first children are in within seconds instead of all at
# the end, only one thread competes with everything else for the CPU (a
# teacher's page next door answered in under about 2 s at forty at once),
# and a sign-in or a password change holds no database connection while it
# waits (auth_service.login and routes_auth.change_password hand theirs back
# first). The total work for a class is the same, so the last child of a
# group waits about as long as before: that only shortens with a bigger plan.
#
# The wait is bounded twice:
#   * in time: a request that has not had its turn within
#     PASSWORD_GATE_WAIT_SECONDS raises PasswordWorkBusy, which the sign-in
#     and change-password routes answer as 503 SIGN_IN_BUSY in the person's
#     own words, and anything else as 503 SERVER_BUSY
#     (core/error_handling.py). Sixty seconds keeps a request that gets its
#     turn inside the page's own 90 s wait;
#   * in number (PASSWORD_GATE_MAX_WAITING): every waiting request occupies
#     one of the worker's forty threads. Measured at sixty at once with no
#     cap, the threads ran out: the health check and a teacher's page waited
#     about 40 s, dashboards held their database connections while waiting
#     for a thread until the pool ran out, and some sign-ins finished after
#     their page had given up. A request beyond the cap is told it is busy
#     at once instead.
#
# What goes through it: every full-cost password hash and verify, as ONE
# pass per request, including the two verifies of a first-password sign-in
# (verify_sign_in_password). What does not:
#   * hash_first_password, 8 rounds, about 17 ms; an import hashes hundreds
#     of them under the school's lock, and queueing each behind the
#     sign-ins would hold that lock for minutes;
#   * backup codes (hash_backup_codes, verify_backup_code): ten of them take
#     about 17 s at 0.15 CPU. Through the gate that would stall every
#     sign-in on the platform for 17 s each time an admin set up two-factor,
#     moved a phone or used a backup code; and ten separate turns could
#     each wait the full minute, so the page showing the new codes would
#     give up first. Outside it, they share the CPU with the one check in
#     the gate, as all password work did before: sign-ins slow down for
#     those seconds instead of stopping, and the admin's request is never
#     told it is busy.
#
# The gate is per process. Production runs one worker; a second worker would
# have its own gate and its own share of the CPU.
# ---------------------------------------------------------------------------

PASSWORD_GATE_WAIT_SECONDS = 60.0
# At most this many requests wait for a turn; the next is told it is busy at
# once, so waiting requests never take all of the worker's forty threads
# (see above). Measured on 17 Dec 2026, sixty children at once, each pressing
# Sign In again half a minute after being told it was busy: no errors, no
# "too many attempts", every child in by 119 s, and a teacher's page next
# door under 1 s. Without it, a teacher's page waited 48 s and dashboards
# ran the pool dry. The busy sentences say "half a minute" for this reason:
# pressing again every few seconds used up the 120 sign-ins a minute one
# school address is allowed (144 refusals in the same measurement). Must
# stay well below the worker's thread count (a test pins this). None would
# mean no cap.
PASSWORD_GATE_MAX_WAITING: int | None = 30


class PasswordWorkBusy(Exception):
    """A request waited too long for its turn at password work. Carries no
    message for a person: the route that catches it knows who is asking."""


_password_gate = threading.BoundedSemaphore(1)
_password_gate_held = threading.local()
_password_gate_waiting_lock = threading.Lock()
_password_gate_waiting = 0


@contextmanager
def password_gate():
    """Hold the one turn at full-cost password work for the duration of the
    block. Re-entrant within a thread, so a function that holds it can call
    another that also asks for it (verify_sign_in_password calls
    verify_password and verify_dummy_password) and the request still passes
    the gate once. Released on every way out of the block, an exception
    included."""
    global _password_gate_waiting
    depth = getattr(_password_gate_held, "depth", 0)
    if depth:
        _password_gate_held.depth = depth + 1
        try:
            yield
        finally:
            _password_gate_held.depth = depth
        return

    with _password_gate_waiting_lock:
        cap = PASSWORD_GATE_MAX_WAITING
        if cap is not None and _password_gate_waiting >= cap:
            raise PasswordWorkBusy()
        _password_gate_waiting += 1
    try:
        acquired = _password_gate.acquire(timeout=PASSWORD_GATE_WAIT_SECONDS)
    finally:
        with _password_gate_waiting_lock:
            _password_gate_waiting -= 1
    if not acquired:
        raise PasswordWorkBusy()
    _password_gate_held.depth = 1
    try:
        yield
    finally:
        _password_gate_held.depth = 0
        _password_gate.release()


def hash_password(password: str) -> str:
    with password_gate():
        return pwd_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    # A password bcrypt cannot be given at all (one containing a NUL byte,
    # or text that is not valid Unicode) is not anyone's password. It used
    # to raise from inside the hasher and surface as a 500 on sign-in;
    # it is simply wrong.
    try:
        with password_gate():
            return pwd_context.verify(password, password_hash)
    except (ValueError, UnicodeError):
        return False


def hash_backup_codes(codes: list[str]) -> list[str]:
    """A new set of backup codes, hashed at full cost, outside the password
    gate (see the note above password_gate)."""
    return [pwd_context.hash(code) for code in codes]


def verify_backup_code(code: str, code_hash: str) -> bool:
    """verify_password() for one backup code, outside the password gate (see
    the note above password_gate)."""
    try:
        return pwd_context.verify(code, code_hash)
    except (ValueError, UnicodeError):
        return False


# A7 fix (30 Sep 2026 security/DPDP review): a login attempt against an
# identifier that matches no account used to skip bcrypt entirely and return
# immediately, while an attempt against a real account always ran a bcrypt
# verify first -- bcrypt is deliberately slow (~100ms+), so the two cases
# were trivially distinguishable by response time alone, letting an attacker
# enumerate valid identifiers without ever seeing a different status code or
# message. Hashed once at import time (a fixed, unguessable plaintext -- it
# is never anyone's real password) so auth_service.login() can run the same
# bcrypt verify on this constant when no user is found, equalizing the
# timing of both code paths.
_DUMMY_PASSWORD_HASH = hash_password("0f3a9c2e-7b1d-4e5a-9f8c-timing-equalization-only")


def verify_dummy_password() -> None:
    """Run a throwaway bcrypt verify, purely to burn the same wall-clock time
    a real verify_password() call would have taken. See _DUMMY_PASSWORD_HASH
    above for why this exists."""
    with password_gate():
        pwd_context.verify("irrelevant-input", _DUMMY_PASSWORD_HASH)


# Phase 5 Batch 3 (P5-D4, 15 Dec 2026): first passwords Krama generates are
# hashed at 8 bcrypt rounds, not 12. They are 12 random characters from a
# 54-character alphabet (about 69 bits; routes_roster._generate_initial_password),
# and their owner must replace them at first sign-in (must_change_password),
# when the chosen password is hashed at the full cost. The cost factor exists
# to slow the guessing of passwords people choose; a random 69-bit secret is
# out of reach at 8 rounds too. At 12 rounds a 500-person import spent 97% of
# its time hashing (142.8 s of 142.8 s in the sandbox, about 15 minutes on
# production's 0.15 CPU), with the school locked throughout.
FULL_PASSWORD_ROUNDS = int(_DUMMY_PASSWORD_HASH.split("$")[2])
FIRST_PASSWORD_ROUNDS = 8
_first_password_hasher = _bcrypt.using(rounds=FIRST_PASSWORD_ROUNDS)


def hash_first_password(password: str) -> str:
    """Only for a password Krama generates and its owner must replace at
    first sign-in (an account's first password, an admin's reset, New Slips).
    Every password a person chooses goes through hash_password()."""
    return _first_password_hasher.hash(password)


def _hash_rounds(password_hash: str) -> int | None:
    try:
        return int(password_hash.split("$")[2])
    except (AttributeError, IndexError, ValueError):
        return None


def verify_sign_in_password(password: str, password_hash: str) -> bool:
    """verify_password() for the sign-in form. A cheaper first-password hash
    would answer a wrong password about 16 times faster than a full-cost
    one, telling whoever is guessing which codes belong to people who have
    not signed in yet (every newly imported child). So, as for a code that
    matches no account (A7), the dummy full-cost verify runs as well: every
    sign-in attempt costs at least one full-cost verify. The remaining
    difference is the cheap verify on top, about 1/16 (6%) of a full one,
    and it makes such an attempt slower, not faster.

    Both verifies are one pass through the password gate (Phase 6 Batch 2),
    so this waits in the queue exactly as often as a sign-in against a
    full-cost hash, or against a code that matches no account: once."""
    with password_gate():
        matched = verify_password(password, password_hash)
        rounds = _hash_rounds(password_hash)
        if rounds is not None and rounds < FULL_PASSWORD_ROUNDS:
            verify_dummy_password()
    return matched


# 2026-08-19 security hardening: a length/character-class check alone still
# lets through "Password1" or "Welcome123" -- both technically pass the old
# rule but are at the top of every real-world breach/credential-stuffing
# wordlist. Rather than trying to enumerate every "word + trailing digits"
# combination as a literal string (an unmaintainable, easily-dodged list),
# _base_word() below strips the part a person predictably bolts on --
# trailing digits, a trailing "!" -- and undoes common leetspeak swaps
# (P@ssw0rd -> password), then checks the remaining root against this
# small set of common password roots. It is deliberately NOT an attempt to
# replicate a full breached-password API (e.g. Have I Been Pwned's
# k-anonymity range API) -- that would mean an outbound network call from
# every password-change request, a new external dependency and failure
# mode, for a check whose highest-value target (the passwords below, which
# dominate real breach corpora) it already catches locally, instantly, and
# offline.
_COMMON_PASSWORD_ROOTS = frozenset(
    {
        "password", "qwerty", "qwertyuiop", "letmein", "welcome", "admin", "administrator",
        "iloveyou", "trustno", "sunshine", "princess", "football", "baseball", "dragon",
        "monkey", "shadow", "master", "superman", "batman", "changeme", "root", "student",
        "teacher", "school", "mypassword", "qazwsx", "zxcvbnm", "abcdef", "abcdefg",
        "abcdefgh", "passw0rd", "p@ssword",
    }
)

# A handful of specific full patterns (keyboard walks with interspersed
# digits, e.g. "1qaz2wsx") that _base_word()'s trailing-strip wouldn't
# catch since the digits aren't only at the end -- checked as exact,
# unmodified (lowercased) matches rather than against the root set above.
_COMMON_FULL_PATTERNS = frozenset({"1qaz2wsx", "1qaz2wsx3edc", "1q2w3e4r", "q1w2e3r4"})

_LEET_SUBSTITUTIONS = {"@": "a", "$": "s", "0": "o", "1": "i", "3": "e", "!": "i"}


def _base_word(password: str) -> str:
    """Lowercase, strip a trailing run of digits/"!" (the part people
    predictably append to satisfy a "must include a number" rule), then
    undo leetspeak substitutions on what's left -- turns "Password123",
    "P@ssw0rd!", and "welcome1" all into their plain-word root so one entry
    in _COMMON_PASSWORD_ROOTS covers every trivial variant of it."""
    lowered = password.lower()
    stripped = lowered.rstrip("0123456789!")
    return "".join(_LEET_SUBSTITUTIONS.get(ch, ch) for ch in stripped)


def _is_trivially_patterned(password: str) -> bool:
    """Catches sequential runs ("12345678", "abcdefgh") and single-character
    repeats ("aaaaaaaa") that a fixed wordlist won't enumerate but are just
    as weak -- these are pattern checks, not membership checks."""
    if len(set(password)) == 1:
        return True
    lowered = password.lower()
    ascending = all(ord(lowered[i + 1]) - ord(lowered[i]) == 1 for i in range(len(lowered) - 1))
    descending = all(ord(lowered[i]) - ord(lowered[i + 1]) == 1 for i in range(len(lowered) - 1))
    return ascending or descending


MAX_PASSWORD_BYTES = 72


def strong_password_issue(password: str) -> str | None:
    """Return a human-readable validation error, or None if the password is strong enough.

    Applied wherever a PERSON chooses a password: the self-service
    change-password path, and a first password a school types into the bulk
    sheet's optional `password` column (routes_roster.py). Not applied to
    the passwords the system generates itself -- those are random, and a
    rule about memorable-but-weak choices has nothing to say about them.

    The browser runs the same rules as the person types
    (frontend/lib/passwordRules.ts, pinned to this file by its unit tests).
    A rule added here must be added there.
    """
    # Sign-in compares exactly what was typed. A password saved with its
    # edge spaces quietly removed (which is what change-password used to do)
    # then fails at the next sign-in for the person who typed it, or for the
    # password manager that saved it. Refused instead, so what was typed is
    # what is stored.
    if password != password.strip():
        return "Password can't start or end with a space."
    # Nothing a keyboard types into a password box: a pasted tab or line
    # break, a NUL byte the hasher would choke on, half of a surrogate pair.
    try:
        encoded = password.encode("utf-8")
    except UnicodeError:
        return "Password contains characters that can't be used. Please type it again."
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in password):
        return "Password contains characters that can't be used. Please type it again."
    if len(password) < 8:
        return "Password must be at least 8 characters."
    # bcrypt reads only the first 72 bytes. Anything longer would be
    # accepted, and then so would any other password with the same first 72.
    # The limit is in bytes; the sentence says "characters" when that is the
    # same thing, and says why when it is not (a Devanagari letter is three).
    if len(encoded) > MAX_PASSWORD_BYTES:
        if len(password) > MAX_PASSWORD_BYTES:
            return "Password is too long. Keep it to 72 characters or fewer."
        return "Password is too long for the letters it uses. Please shorten it a little."
    if not re.search(r"[A-Za-z]", password):
        return "Password must include at least one letter."
    if not re.search(r"[0-9]", password):
        return "Password must include at least one number."
    if password.lower() in _COMMON_FULL_PATTERNS or _base_word(password) in _COMMON_PASSWORD_ROOTS:
        return "That password is too common and easy to guess. Please choose a less predictable one."
    if _is_trivially_patterned(password):
        return "That password is a predictable pattern (repeated or sequential characters). Please choose something less guessable."
    return None


# B11 fix (30 Sep 2026 review): STUDENT sessions previously renewed on the
# same 24-hour idle window as every other role, on shared/school-lab
# computers, indefinitely for as long as the device kept being used by
# *someone*. Roles not listed here keep the global ACCESS_TOKEN_EXPIRE_MINUTES
# idle window unchanged; see session_service.py's MAX_SESSION_LIFETIME_MINUTES_BY_ROLE
# for the companion absolute-lifetime cap on the same role.
ACCESS_TOKEN_EXPIRE_MINUTES_BY_ROLE: dict[str, int] = {
    "STUDENT": 480,  # 8 hours -- covers a full school day without renewing indefinitely overnight
}


def expire_minutes_for_role(role: str) -> int:
    return ACCESS_TOKEN_EXPIRE_MINUTES_BY_ROLE.get(role, ACCESS_TOKEN_EXPIRE_MINUTES)


def password_fingerprint(password_hash: str) -> str:
    """A short, keyed digest of a stored password hash, carried in a token
    as its "pwd" claim (3 Oct 2026).

    Why it exists. "Changing a password ends every session" used to rest on
    one comparison: a token's `iat` against `password_changed_at`. Both are
    clock readings, compared in whole seconds, so anything stamped in the
    same second as the change survived it -- a token renewed a moment
    before, or one from a sign-in with the OLD password that was already in
    flight when the change committed. That mattered little while a change
    always ended the session that made it. It matters now that the browser
    making the change can stay signed in: the old tokens of that same
    session must die and its new one must not.

    A token now also says WHICH password it was issued under. The moment
    the stored hash changes -- by its owner, or by an admin's reset -- every
    token issued under the old one stops matching, whatever the clocks say
    (dependencies.py, get_current_user). The `iat` check stays as the
    mechanism for tokens minted before this claim existed.

    Keyed with SECRET_KEY so the claim says nothing about the hash to
    anyone who reads a token; 64 bits is far more than a mismatch check
    needs.
    """
    return hmac.new(SECRET_KEY.encode("utf-8"), password_hash.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def create_access_token(
    subject: str,
    role: str,
    session_id: str | None = None,
    password_hash: str | None = None,
) -> str:
    """`session_id` (the "sid" claim) is the stable identifier of a single
    login for the life of that login, distinct from `exp`/`iat` which move
    on every sliding-renewal reissue (see dependencies.py's get_current_user).
    A fresh login passes a newly generated session_id (see auth_service.login
    and routes_auth.py's two_factor_verify_login, which also create the
    matching UserSession row); a renewal passes the sid already on the token
    being renewed, so the session stays the same "device" in the user's
    Security Settings list across the whole login, not a new row every
    renewal. session_id is optional only for backward compatibility with
    call sites that don't yet track sessions (e.g. tests exercising the
    token mechanics directly) -- a token with no sid simply isn't subject to
    the per-session revocation/lifetime checks in get_current_user().

    `password_hash` is the account's stored hash at the moment of issue; it
    becomes the "pwd" claim (see password_fingerprint). Every real issuer
    passes it. Optional for the same reason session_id is.
    """
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=expire_minutes_for_role(role))
    payload = {"sub": subject, "role": role, "exp": expire, "iat": now}
    if session_id:
        payload["sid"] = session_id
    if password_hash:
        payload["pwd"] = password_fingerprint(password_hash)
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


TWO_FACTOR_CHALLENGE_EXPIRE_MINUTES = 5


def create_two_factor_challenge_token(subject: str, password_hash: str | None = None) -> str:
    """A short-lived, single-purpose token for the gap between "password
    verified" and "2FA code verified" during login.

    Deliberately NOT a real access token -- it carries a "purpose" claim
    that get_current_user() explicitly rejects (see dependencies.py), so
    even if this token leaked in transit it could not be used to call any
    authenticated endpoint. It can only be redeemed at
    POST /api/auth/2fa/verify-login, and only for 5 minutes.

    `password_hash` is the hash the password step was just passed against;
    it rides along as the same "pwd" claim an access token carries (see
    password_fingerprint), so the second step can refuse to finish a
    sign-in whose password has been changed or reset in the meantime.
    """
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=TWO_FACTOR_CHALLENGE_EXPIRE_MINUTES)
    payload = {"sub": subject, "purpose": "2fa_challenge", "exp": expire, "iat": now}
    if password_hash:
        payload["pwd"] = password_fingerprint(password_hash)
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def two_factor_challenge_password_claim(token: str) -> str | None:
    """The "pwd" claim of a valid 2FA challenge token, or None if it has
    none (one issued before the claim existed) or is not such a token."""
    payload = decode_token(token)
    if not payload or payload.get("purpose") != "2fa_challenge":
        return None
    claim = payload.get("pwd")
    return claim if isinstance(claim, str) and claim else None


def decode_two_factor_challenge_token(token: str) -> str | None:
    """Return the user id encoded in a valid, unexpired 2FA challenge token, or None."""
    payload = decode_token(token)
    if not payload or payload.get("purpose") != "2fa_challenge":
        return None
    return payload.get("sub")


TWO_FACTOR_MOVE_EXPIRE_MINUTES = 10


def secret_fingerprint(secret: str) -> str:
    """A keyed digest of a two-factor secret, for a move token to name the
    exact new secret it was issued for without carrying it (NEW-P3-1)."""
    return hmac.new(SECRET_KEY.encode("utf-8"), ("totp:" + secret).encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def create_two_factor_move_token(
    subject: str, *, password_hash: str, pending_secret: str, session_id: str | None
) -> str:
    """The ticket between the two steps of Move To A New Phone (NEW-P3-1,
    Phase 4 Batch 6, 10 Dec 2026).

    Step one proves the account's password and its current second factor and
    stores a new, unconfirmed secret; step two confirms a code from the new
    phone. This token is what ties the two together: it is good for ten
    minutes, for this account, under this password, for this one new secret
    (a second start replaces the secret, so an older ticket stops matching),
    and in the one session that started it. Like the sign-in challenge it
    carries a "purpose" claim, so get_current_user refuses it as an access
    token."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": subject,
        "purpose": "2fa_move",
        "exp": now + timedelta(minutes=TWO_FACTOR_MOVE_EXPIRE_MINUTES),
        "iat": now,
        "pwd": password_fingerprint(password_hash),
        "new": secret_fingerprint(pending_secret),
        "msid": session_id or "",
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def decode_two_factor_move_token(token: str) -> dict | None:
    """The claims of a valid, unexpired move token, or None."""
    payload = decode_token(token) if isinstance(token, str) and token else None
    if not payload or payload.get("purpose") != "2fa_move":
        return None
    return payload


def decode_token(token: str) -> dict | None:
    """The claims of a valid, unexpired token signed with SECRET_KEY under
    ALGORITHM, or None for anything else.

    PyJWT since 13 Oct 2026 (it replaced python-jose, whose 3.5.0 carries
    CVE-2026-85394 with no fixed release). The two libraries write the same
    HS256 token byte for byte, so tokens issued before the switch still
    verify. `algorithms` stays a one-item list: a token signed any other way,
    including "none", is refused. PyJWTError is the base of every refusal
    PyJWT raises (bad signature, expired, malformed, wrong algorithm). The
    other three are for text that cannot be a token at all -- a lone UTF-16
    surrogate in a JSON body, for one, raises UnicodeEncodeError before PyJWT
    looks at it -- so that, too, is a refusal and never a server error."""
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except (jwt.PyJWTError, UnicodeError, ValueError, TypeError):
        return None
