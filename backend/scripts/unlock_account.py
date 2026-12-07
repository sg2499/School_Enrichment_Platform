"""Opens a locked sign-in (R3-1, 4 Dec 2026): the way back in when nobody on a screen can.

Five wrong passwords lock an account: a student for 2 minutes, a teacher for 5,
an admin or Super Admin for 15. A teacher or school admin can unlock their own
people on screen, and a Super Admin can unlock any admin, teacher or student
(another Super Admin only through the API: no screen lists Super Admins).
This script is the way back in for a Super Admin, and for any case where
there is nobody to press Unlock:
the only Super Admin is the one locked out, and someone keeps sending wrong
passwords, so waiting does not help.

It changes nothing but the lock: not the password, not the sessions, the same
as Unlock on screen (auth_service.unlock_account), with the same two audit
rows.

Read-only unless --apply (then it needs --by and asks YES). Run from backend/:

    python scripts/unlock_account.py --email you@example.com
    python scripts/unlock_account.py --email you@example.com --by you@example.com --apply
    python scripts/unlock_account.py --code TCH-KRAM-0002

--email or --code says whose lock to open. --by is the email of an active
Super Admin account the unlock is recorded against; it may be the locked
account itself, since whoever can run this already holds the database.

Set the database address at a prompt, so it is never typed into a command
(and so never lands in the shell's history):

    $env:ENVIRONMENT = "development"
    $env:DATABASE_URL = Read-Host "Paste the production database's External connection string"
    python scripts/unlock_account.py --email you@example.com
    Remove-Item Env:DATABASE_URL
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def find_account(db, *, email: str | None, code: str | None):
    """The account the operator named, or None."""
    from sqlalchemy import func

    from app.models import Student, Teacher, User

    if email:
        return db.query(User).filter(func.lower(User.email) == email.strip().lower()).first()
    wanted = (code or "").strip().lower()
    student = db.query(Student).filter(func.lower(Student.student_code) == wanted).first()
    if student is not None:
        return student.user
    teacher = db.query(Teacher).filter(func.lower(Teacher.teacher_code) == wanted).first()
    return teacher.user if teacher is not None else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--email", default=None, help="the locked account's email")
    who.add_argument("--code", default=None, help="the locked account's sign-in code")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--by", default=None, help="your Super Admin account's email (needed with --apply)")
    parser.add_argument("--yes", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    from app.database import SessionLocal, engine
    from app.services.auth_service import is_locked_anywhere, minutes_left_anywhere, unlock_account
    from scripts.apply_answer_units import mask_database_url
    from scripts.operator_guard import not_a_super_admin_message, super_admin_by_email

    print(f"Target database: {mask_database_url(str(engine.url))}")
    if "sqlite" in str(engine.url):
        print("WARNING: DATABASE_URL is not set (or points at SQLite) -- this is not production.")
    db = SessionLocal()
    try:
        account = find_account(db, email=args.email, code=args.code)
        if account is None:
            print("No account has that email or code. Nothing was changed.")
            return 1
        if not is_locked_anywhere(db, account):
            print(f"That {account.role.replace('_', ' ').title()} account is not locked. Nothing to do.")
            return 0
        print(
            f"That {account.role.replace('_', ' ').title()} account is locked for "
            f"{minutes_left_anywhere(db, account)} more minute(s)."
        )
        if not args.apply:
            print("\nREAD ONLY: to open it now, add --by and your Super Admin email, then --apply")
            print("(for example: --by you@example.com --apply).")
            return 0
        operator = super_admin_by_email(db, args.by)
        if operator is None:
            print(not_a_super_admin_message(args.by))
            return 1
        if not args.yes and input("\nOpen this account's sign-in now? Type YES: ").strip() != "YES":
            print("Cancelled; nothing written.")
            return 0
        from sqlalchemy.exc import SQLAlchemyError

        try:
            unlock_account(db, account, actor=operator, request=None)
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            first = str(getattr(exc, "orig", exc)).strip().splitlines()[0][:200]
            print(f"Nothing was changed: the database refused it ({first}).")
            return 1
        print("Done: the account can sign in again now. Its password and sessions are unchanged.")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
