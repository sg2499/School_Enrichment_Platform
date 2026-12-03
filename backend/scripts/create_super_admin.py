"""One-time bootstrap: creates a platform-operator (SUPER_ADMIN) account.

Why this exists: every account-creation path in the product creates a
school-scoped account (a new school's first ADMIN, tied to one SchoolAdmin
row, is added by the Super Admin; the operator-key endpoint that did it
before was removed in Phase 3, A-026) -- there is no endpoint that creates
the platform-wide SUPER_ADMIN role. That role is deliberately
more restricted in a different direction: it has no school of its own
(auth_service.py's user_payload() skips the SchoolAdmin lookup for it
entirely), but it is the ONLY role allowed to move Chapter/ConceptLesson/
Question through draft -> review -> publish (routes_curriculum_admin.py) --
a school's own ADMIN (e.g. a school coordinator's account) can map
already-published content into their school's calendar, but can never
publish anything themselves. Discovered this gap for real on 18 Aug 2026:
after loading all 15 real Class 5 Maths chapters, nobody could review or
publish them because no SUPER_ADMIN account existed anywhere in the
system yet.

Deliberately a standalone script, not an HTTP endpoint: creating the first
platform operator is a rare, one-time (or very-low-frequency) action, and
-- same reasoning as import_class5_maths.py -- writing a new privileged
account directly into the production database is exactly the kind of
action that should be a visible, deliberate step you run yourself with
production credentials you hold, not something exposed over HTTP or run
by an agent.

It only ever creates a NEW account (A-037, his decision of 30 Nov 2026). It used
to promote an existing account instead when the email was taken, and a promoted
account kept every session it already had: the role is read from the database
on each request, so a school admin's open session -- already past two-factor --
returned platform-wide Super Admin data the moment the role changed (proven in
a test). It also kept its school profile, and the password the script had just
asked for was silently thrown away. A school's account and the platform
operator's are kept apart: an email that already has an account is refused, and
the Super Admin is made with an email of its own.

Every account it creates is recorded as audit event `auth.super_admin.created`,
in the same commit as the account.

Usage (from backend/, with DATABASE_URL set to the target database):
    python scripts/create_super_admin.py --email you@example.com --full-name "Your Name"
You'll be prompted for a password (not echoed, not passed on the command
line where it could end up in shell history).
"""
import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--email", required=True, help="Login email for the new SUPER_ADMIN account.")
    parser.add_argument("--full-name", required=True, help="Display name.")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip the interactive confirmation prompt (for non-interactive/CI use).",
    )
    args = parser.parse_args()

    from sqlalchemy import func

    from app.core.security import hash_password, strong_password_issue
    from app.database import SessionLocal, engine
    from app.models import User
    from app.services.audit_service import log_audit_event

    email = args.email.strip().lower()
    if "@" not in email or email.startswith("@") or email.endswith("@"):
        print(f"'{email}' doesn't look like a valid email address.")
        return 1

    def mask_database_url(url: str) -> str:
        if "@" not in url:
            return url
        scheme_and_creds, host_and_rest = url.rsplit("@", 1)
        scheme = scheme_and_creds.split("://", 1)[0] if "://" in scheme_and_creds else ""
        return f"{scheme}://***:***@{host_and_rest}"

    print(f"Target database: {mask_database_url(str(engine.url))}")
    if "sqlite" in str(engine.url):
        print("WARNING: DATABASE_URL is not set (or points at SQLite) -- this will NOT write to production.")

    # Before anything is asked for: an email that already has an account is
    # refused outright, whatever its role. No password is asked for a run that
    # cannot use one. Compared lowercased, as sign-in does
    # (auth_service: func.lower(User.email)), so an older row stored with
    # capitals is still found.
    db = SessionLocal()
    try:
        existing = db.query(User).filter(func.lower(User.email) == email).first()
        if existing:
            print(f"{email} already has an account ({existing.role}). Nothing was changed.")
            print("A Super Admin is made with an email of its own -- a school's account is never promoted.")
            return 1
    finally:
        db.close()

    password = getpass.getpass("Password for the new SUPER_ADMIN account: ")
    confirm = getpass.getpass("Confirm password: ")
    if password != confirm:
        print("Passwords did not match.")
        return 1
    issue = strong_password_issue(password)
    if issue:
        print(f"Weak password: {issue}")
        return 1

    db = SessionLocal()
    try:
        # Checked again after the prompts, in case the email was taken while
        # they were being answered; the unique email index is the last word.
        if db.query(User.id).filter(func.lower(User.email) == email).first():
            print(f"{email} already has an account. Nothing was changed.")
            return 1

        if not args.yes:
            answer = input(f"Create new SUPER_ADMIN account {email!r} ({args.full_name!r})? Type YES to proceed: ")
            if answer.strip() != "YES":
                print("Aborted.")
                return 1

        user = User(
            full_name=args.full_name.strip(),
            email=email,
            password_hash=hash_password(password),
            role="SUPER_ADMIN",
            is_active=True,
        )
        db.add(user)
        db.flush()
        # In the same commit as the account, so it never exists unrecorded.
        # No password or secret goes in it.
        log_audit_event(db, "auth.super_admin.created", details={
            "superAdminId": user.id, "email": email, "fullName": user.full_name, "via": "create_super_admin.py",
        })
        db.commit()
        print(f"Created SUPER_ADMIN account: {args.full_name} <{email}> (id={user.id})")
        print("Sign in at the login page with this email/password to reach the Curriculum Studio's")
        print("platform-admin view (draft / review / publish chapters).")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
