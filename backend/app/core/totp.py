"""TOTP-based two-factor authentication helpers (2026-07-21 security audit, Phase 2).

Kept as its own module rather than folded into security.py so the optional
pyotp/qrcode dependency stays isolated to the one feature that needs it.
"""
import base64
import io
import secrets as secrets_module
import time

import pyotp
import qrcode

from app.core.brand import PRODUCT_NAME

# The name an authenticator app files the account under, shown above the
# person's login. It read "MathPath" until 3 Oct 2026 -- the name of the
# product this code was first written for, which a school admin setting up
# two-factor here has never heard of. It is only read when an account is
# ENROLLED: entries already in someone's authenticator keep the name they
# were added under, and their codes keep working (the secret is what
# matters, not the label).
ISSUER_NAME = PRODUCT_NAME
BACKUP_CODE_COUNT = 10


def generate_totp_secret() -> str:
    return pyotp.random_base32()


def totp_provisioning_uri(secret: str, account_label: str) -> str:
    return pyotp.totp.TOTP(secret).provisioning_uri(name=account_label, issuer_name=ISSUER_NAME)


def totp_qr_code_data_url(uri: str) -> str:
    """Render the otpauth:// URI as a QR code PNG, returned as a base64 data URL.

    Generated server-side (rather than a frontend QR library) to match this
    codebase's existing convention of returning images as base64 data URLs
    (see profile photos in routes_auth.py) instead of adding a new frontend
    dependency for a one-time setup screen.
    """
    image = qrcode.make(uri)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


# How many 30-second steps either side of "now" a code is still accepted
# for: one step of clock drift on either side, standard practice for TOTP.
TOTP_VALID_WINDOW = 1


def _now() -> float:
    """The clock the two-factor checks read. Its own function so tests can
    freeze it at an exact 30-second step (A-014, 2 Dec 2026)."""
    return time.time()


def matched_totp_step(secret: str, code: str) -> int | None:
    """The 30-second step whose code this is, or None if it matches none.

    Accepts exactly what pyotp's verify(valid_window=1) accepts -- the code
    for the current step or the step either side -- but says WHICH step
    matched, so a caller can refuse a code from a step already used (A-014,
    2 Dec 2026). Before this, sign-in recorded the step of the clock, not
    of the code: a code typed early (the phone a few seconds ahead) was
    filed under the step before its own and so could be used again once
    its own step arrived, and the code that turned two-factor on was never
    recorded at all.

    Built only from pyotp's own pieces (generate_otp, its interval, its
    timing-safe string compare). All three candidate steps are always
    compared, so the time taken does not show which step matched.
    """
    if not secret or not code:
        return None
    try:
        Totp = pyotp.TOTP(secret)
        Candidate = str(code).strip()
        CurrentStep = int(_now() // Totp.interval)
        Matched = None
        for Offset in range(-TOTP_VALID_WINDOW, TOTP_VALID_WINDOW + 1):
            Step = CurrentStep + Offset
            if pyotp.utils.strings_equal(Candidate, str(Totp.generate_otp(Step))) and Matched is None:
                Matched = Step
        return Matched
    except Exception:
        return None


def verify_totp_code(secret: str, code: str) -> bool:
    return matched_totp_step(secret, code) is not None


def generate_backup_codes(count: int = BACKUP_CODE_COUNT) -> list[str]:
    """Generate one-time backup codes, returned in plaintext exactly once.

    Callers must hash these (see app.core.security.hash_password) before
    storing -- the caller never persists the plaintext, only shows it to the
    user at generation time, the same trust model as a password.
    """
    return [f"{secrets_module.token_hex(4)}-{secrets_module.token_hex(2)}" for _ in range(count)]
