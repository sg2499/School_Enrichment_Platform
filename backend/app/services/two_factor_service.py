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
import re
from dataclasses import dataclass

from fastapi import Request
from sqlalchemy import or_
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.core.errors import api_error
from app.core.security import verify_backup_code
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
BACKUP_CODE_USED = "That backup code has just been used. Each one works only once, so enter another."


def refuse_if_locked(user: User) -> None:
    """A 423 in the account's own words, if wrong codes or passwords have
    locked it."""
    if is_account_locked(user):
        api_error(
            423,
            "ACCOUNT_LOCKED",
            code_lockout_message(user.role, minutes=lock_minutes_left(user), just_locked=False),
        )


# A six-digit code is an authenticator code, never a backup code: every
# backup code Krama has issued looks like "1a2b3c4d-5e6f"
# (totp.generate_backup_codes, unchanged since the platform began; a test
# pins the two together), and a backup code is checked by an exact
# comparison. So a mistyped or expired six-digit code is not put through the
# ten full-cost backup-code checks -- about 17 s at production's 0.15 CPU,
# competing with a class signing in (Phase 6 Batch 2).
# The answer is the same as before; it only arrives sooner.
SIX_DIGITS = re.compile(r"[0-9]{6}")


def matching_backup_code(code: str, stored_hashes: list[str]) -> str | None:
    """The stored hash `code` matches, or None. Outside the password gate,
    as all backup-code work is (security.py, the note above password_gate)."""
    if SIX_DIGITS.fullmatch(code):
        return None
    for stored_hash in stored_hashes:
        if verify_backup_code(code, stored_hash):
            return stored_hash
    return None


def spend_totp_step(db: Session, user: User, step: int) -> bool:
    """Record that the authenticator code from `step` has been used, unless
    a code from that step or later already has been. Returns False if it
    had.

    #298 (NEW-A014-1): this was a read in Python and a write later, so two
    requests carrying the same code at the same instant both read the old
    step and both passed. Now it is one conditional UPDATE: on Postgres the
    second waits on the first's row lock, then re-reads the row, finds the
    step taken and changes nothing. The lock lasts until the caller commits,
    and nothing slow runs between here and there. Nothing is committed here.
    """
    updated = (
        db.query(User)
        .filter(
            User.id == user.id,
            or_(User.totp_last_used_step.is_(None), User.totp_last_used_step < step),
        )
        .update({User.totp_last_used_step: step}, synchronize_session=False)
    )
    if updated != 1:
        return False
    set_committed_value(user, "totp_last_used_step", step)
    return True


def spend_backup_code(db: Session, user: User, stored_hash: str) -> bool:
    """Remove the backup code whose hash is `stored_hash` from the account,
    unless it is no longer there (another request spent it first). Returns
    False if it was gone.

    The account's row is re-read and locked, and the code taken out of the
    list as it is NOW, by its hash -- not by its position in a list read
    before ten slow checks. Any change to `user` not yet written is replaced
    by the row's own values, so call this before changing anything on it.
    Nothing is committed here."""
    db.refresh(user, with_for_update=True)
    stored = json.loads(user.totp_backup_codes_json or "[]")
    if stored_hash not in stored:
        return False
    stored.remove(stored_hash)
    user.totp_backup_codes_json = json.dumps(stored)
    return True


@dataclass(frozen=True)
class SecondFactorProof:
    """What check_own_second_factor found: an authenticator code from
    `step`, or the backup code whose hash is `backup_hash`. Spent by
    spend_second_factor."""

    kind: str  # "authenticator" or "backup code"
    step: int | None = None
    backup_hash: str | None = None


def check_own_second_factor(
    db: Session, user: User, request: Request | None, code: str | None, *, failed_event: str
) -> SecondFactorProof:
    """The checking half of verify_own_second_factor, with nothing spent: a
    caller that has slow work to do after the check (ten new backup codes to
    hash) does it before spend_second_factor, so no row stays locked while
    that work waits its turn. A wrong code is counted, and that commits, as
    before."""
    refuse_if_locked(user)
    Code = (code or "").strip()
    if not Code:
        api_error(400, "VALIDATION_ERROR", CODE_MISSING)

    MatchedStep = matched_totp_step(user.totp_secret, Code)
    if MatchedStep is not None:
        if user.totp_last_used_step is not None and MatchedStep <= user.totp_last_used_step:
            api_error(400, "CODE_ALREADY_USED", CODE_USED)
        return SecondFactorProof("authenticator", step=MatchedStep)

    Matched = matching_backup_code(Code, json.loads(user.totp_backup_codes_json or "[]"))
    if Matched is not None:
        return SecondFactorProof("backup code", backup_hash=Matched)

    if record_failed_attempt(db, user, request, failed_event):
        api_error(
            423,
            "ACCOUNT_LOCKED",
            code_lockout_message(user.role, minutes=lockout_minutes_for_role(user.role)),
        )
    api_error(400, "INVALID_CODE", CODE_WRONG)


def spend_second_factor(db: Session, user: User, proof: SecondFactorProof) -> str:
    """Spend what check_own_second_factor found, or refuse in the same words
    as a code used twice if another request spent it first. Returns
    "authenticator" or "backup code". Nothing is committed here."""
    if proof.kind == "authenticator":
        spent = spend_totp_step(db, user, proof.step)
    else:
        spent = spend_backup_code(db, user, proof.backup_hash)
    if not spent:
        api_error(400, "CODE_ALREADY_USED", CODE_USED if proof.kind == "authenticator" else BACKUP_CODE_USED)
    reset_lockout(user)
    return proof.kind


def verify_own_second_factor(db: Session, user: User, request: Request | None, code: str | None, *, failed_event: str) -> str:
    """Check `code` against `user`'s own second factor and spend it.

    Returns "authenticator" or "backup code". Raises the refusal otherwise.
    Nothing is committed on success: the caller commits the spend together
    with the change it guards, so a refused change never spends a code."""
    return spend_second_factor(db, user, check_own_second_factor(db, user, request, code, failed_event=failed_event))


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
