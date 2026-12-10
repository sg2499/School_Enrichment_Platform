"""Resets a Super Admin's two-factor (NEW-P3-1, Phase 4 Batch 6, 10 Dec 2026).

Two-factor is mandatory for admins and can't be turned off. A School Admin
who has lost their phone and their backup codes is reset on screen by a
Super Admin (Reset Two-Factor, which also gives them a temporary password).
Nobody is above a Super Admin, so this script is the way back in for one:
it turns the account's two-factor off, and the next sign-in asks for it to
be set up again, as for a new admin.

It changes:
  * two-factor: the authenticator secret, any half-done setup or move, the
    backup codes and the record of the last code used are all emptied;
  * sessions: every one ends, so whoever holds the lost phone, or a session
    left open on another computer, is signed out;
  * the sign-in lock, if wrong codes locked the account.
It does not change the password: whoever can run this already holds the
database, and signs in straight afterwards. Sign in and set up two-factor
again at once.

It only ever writes empty values, in one UPDATE, and never reads a stored
secret, so it works without TOTP_ENCRYPTION_KEY in the environment.

School Admin accounts are refused here: the screen also issues a temporary
password, so that someone who knows the old one can't set up two-factor
first. Teachers and students have no two-factor.

Read-only unless --apply (then it needs --by and asks YES). Run from backend/:

    python scripts/reset_two_factor.py --email you@example.com
    python scripts/reset_two_factor.py --email you@example.com --by you@example.com --apply

--by is the email of an active Super Admin account the reset is recorded
against; it may be the account being reset.

Set the database address at a prompt, so it is never typed into a command
(and so never lands in the shell's history):

    $env:ENVIRONMENT = "development"
    $env:DATABASE_URL = Read-Host "Paste the production database's External connection string"
    python scripts/reset_two_factor.py --email you@example.com
    Remove-Item Env:DATABASE_URL
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROLE_WORDS = {"ADMIN": "School Admin", "TEACHER": "Teacher", "STUDENT": "Student", "SUPER_ADMIN": "Super Admin"}


def find_account(db, email: str):
    from sqlalchemy import func

    from app.models import User

    return db.query(User).filter(func.lower(User.email) == (email or "").strip().lower()).first()


def refusal_for(account) -> str | None:
    """Why this account can't be reset here, or None if it can."""
    if account.role == "ADMIN":
        return (
            f"{account.full_name} is a School Admin. Reset their two-factor on screen instead (School Setup, "
            "School Admins, Reset Two-Factor), which also gives them a temporary password. Nothing was changed."
        )
    if account.role != "SUPER_ADMIN":
        return f"{account.full_name} is a {ROLE_WORDS.get(account.role, account.role)}, and has no two-factor. Nothing was changed."
    return None


def reset_two_factor(db, account, operator) -> int:
    """Empties the account's two-factor, ends its sessions and opens its lock,
    with two audit rows. Writes only; never reads a secret. Returns the
    number of sessions ended. Does not commit."""
    from sqlalchemy import update

    from app.models import User, UserSession
    from app.services.audit_service import log_audit_event
    from app.services.auth_service import clear_all_sign_in_locks

    now = datetime.now(timezone.utc)
    users = User.__table__
    db.execute(
        update(users)
        .where(users.c.id == account.id)
        .values(
            totp_secret=None,
            totp_pending_secret=None,
            totp_enabled=False,
            totp_backup_codes_json=None,
            totp_last_used_step=None,
            session_invalidated_at=now,
        )
    )
    ended = (
        db.query(UserSession)
        .filter(UserSession.user_id == account.id, UserSession.revoked_at.is_(None))
        .update({"revoked_at": now}, synchronize_session=False)
    )
    clear_all_sign_in_locks(db, account)
    log_audit_event(
        db,
        "scripts.two_factor_reset",
        user_id=operator.id,
        details={"targetUserId": account.id, "role": account.role, "sessionsEnded": ended},
    )
    log_audit_event(db, "auth.two_factor_reset_by_operator", user_id=account.id, details={"byRole": operator.role})
    return ended


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--email", required=True, help="the Super Admin account's email")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--by", default=None, help="your Super Admin account's email (needed with --apply)")
    parser.add_argument("--yes", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    from app.database import SessionLocal, engine
    from scripts.apply_answer_units import mask_database_url
    from scripts.operator_guard import not_a_super_admin_message, super_admin_by_email

    print(f"Target database: {mask_database_url(str(engine.url))}")
    if "sqlite" in str(engine.url):
        print("WARNING: DATABASE_URL is not set (or points at SQLite) -- this is not production.")
    db = SessionLocal()
    try:
        account = find_account(db, args.email)
        if account is None:
            print("No account has that email. Nothing was changed.")
            return 1
        refusal = refusal_for(account)
        if refusal:
            print(refusal)
            return 1
        if not account.totp_enabled:
            print(f"{account.full_name}'s two-factor is already off. They set it up at their next sign-in. Nothing to do.")
            return 0
        codes_left = len(json.loads(account.totp_backup_codes_json or "[]"))
        print(f"{account.full_name} (Super Admin): two-factor is on, with {codes_left} backup code(s) unused.")
        if not args.apply:
            print("\nREAD ONLY: to reset it, add --by and your Super Admin email, then --apply")
            print("(for example: --by you@example.com --apply).")
            return 0
        operator = super_admin_by_email(db, args.by)
        if operator is None:
            print(not_a_super_admin_message(args.by))
            return 1
        prompt = (
            "\nThis turns off two-factor for this account and signs it out everywhere. "
            "Its password stays the same. Type YES to reset it: "
        )
        if not args.yes and input(prompt).strip() != "YES":
            print("Cancelled; nothing written.")
            return 0
        from sqlalchemy.exc import SQLAlchemyError

        try:
            ended = reset_two_factor(db, account, operator)
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            first = str(getattr(exc, "orig", exc)).strip().splitlines()[0][:200]
            print(f"Nothing was changed: the database refused it ({first}).")
            return 1
        print(
            f"Done: two-factor is off and {ended} session(s) ended. Sign in now with the same password; "
            "Krama asks you to set up two-factor straight away. Save the new backup codes it gives you."
        )
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
