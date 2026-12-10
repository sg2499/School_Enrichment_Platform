"""Proving and clearing an admin's own second factor while signed in
(NEW-P3-1, Phase 4 Batch 6, 10 Dec 2026).

Three signed-in actions now ask for a two-factor code as well as a session:
Move To A New Phone and Regenerate Backup Codes on an admin's own Security
page, and a Super Admin's own code before Reset Two-Factor on a School
Admin. The session alone is not enough for any of them: whoever holds a
stolen session (and perhaps the password) does not hold the phone.

verify_own_second_factor is the one check all three use:
  * a locked account is refused before anything is compared;
  * a current authenticator code is accepted once (A-014: its step is
    recorded, and a code from that step or earlier is refused in words and
    not counted as a wrong guess);
  * an unused backup code is accepted and spent;
  * anything else counts on the same per-account counter as a wrong code at
    sign-in (auth_service.record_failed_attempt): five wrong and the account
    is locked, for signing in too. A per-minute rate limit alone would let a
    stolen twelve-hour session keep guessing six digits.

Every refusal here is a 400 or a 423, never a 401: a signed-in page treats a
401 as "signed out" and would lose the person's place over a typo.
"""
import json

from fastapi import Request
from sqlalchemy.orm import Session

from app.core.errors import api_error
from app.core.security import verify_password
from app.core.totp import matched_totp_step
from app.models import User
from app.services.auth_service import (
    code_lockout_message,
    is_account_locked,
    lock_minutes_left,
    lockout_minutes_for_role,
    record_failed_attempt,
    reset_lockout,
)

CODE_MISSING = "Enter the 6-digit code from your authenticator app, or one of your backup codes."
CODE_WRONG = "That code didn't match. Check your authenticator app, or enter one of your backup codes."
CODE_USED = "That code has just been used. Wait for the next code in your authenticator app, then enter it."


def refuse_if_locked(user: User) -> None:
    """A 423 in the account's own words, if wrong codes or passwords have
    locked it."""
    if is_account_locked(user):
        api_error(
            423,
            "ACCOUNT_LOCKED",
            code_lockout_message(user.role, minutes=lock_minutes_left(user), just_locked=False),
        )


def verify_own_second_factor(db: Session, user: User, request: Request | None, code: str | None, *, failed_event: str) -> str:
    """Check `code` against `user`'s own second factor and spend it.

    Returns "authenticator" or "backup code". Raises the refusal otherwise.
    Nothing is committed on success: the caller commits the spend together
    with the change it guards, so a refused change never spends a code."""
    refuse_if_locked(user)
    Code = (code or "").strip()
    if not Code:
        api_error(400, "VALIDATION_ERROR", CODE_MISSING)

    MatchedStep = matched_totp_step(user.totp_secret, Code)
    if MatchedStep is not None:
        if user.totp_last_used_step is not None and MatchedStep <= user.totp_last_used_step:
            api_error(400, "CODE_ALREADY_USED", CODE_USED)
        user.totp_last_used_step = MatchedStep
        reset_lockout(user)
        return "authenticator"

    StoredHashes = json.loads(user.totp_backup_codes_json or "[]")
    for Index, StoredHash in enumerate(StoredHashes):
        if verify_password(Code, StoredHash):
            del StoredHashes[Index]
            user.totp_backup_codes_json = json.dumps(StoredHashes)
            reset_lockout(user)
            return "backup code"

    if record_failed_attempt(db, user, request, failed_event):
        api_error(
            423,
            "ACCOUNT_LOCKED",
            code_lockout_message(user.role, minutes=lockout_minutes_for_role(user.role)),
        )
    api_error(400, "INVALID_CODE", CODE_WRONG)


def clear_two_factor(user: User) -> None:
    """Two-factor off: no secret, no half-done setup or move, no backup
    codes, no record of a used step. The account then sets it up again the
    way a new admin does (dependencies.py's mandatory-2FA gate sends it
    there)."""
    user.totp_secret = None
    user.totp_pending_secret = None
    user.totp_enabled = False
    user.totp_backup_codes_json = None
    user.totp_last_used_step = None
