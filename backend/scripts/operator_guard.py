"""Shared guards for the operator scripts that delete a school's data (#251, A-017, A-018).

Two questions, answered the same way by every script that asks them:

- Is this school marked as a test school? Only scripts/mark_test_school.py sets
  the mark, and every school is unmarked until someone does. A destructive
  script refuses an unmarked school outright: the school's exact name and a
  typed YES are never permission enough, because a real pilot school in its
  first week looks like a test school in every other way.
- Who is applying this? --by names the Super Admin account the change is
  recorded against (the user on the audit row). It is a record, not a sign-in:
  whoever runs a script already holds the database URL. It refuses an email
  that isn't an active Super Admin, so the record can't name a school's own
  account or a made-up one.
"""

TEST_SCHOOL_SCRIPT = "scripts/mark_test_school.py"


def not_a_test_school_message(school) -> str | None:
    """None for a marked test school; otherwise the sentence the script prints."""
    if getattr(school, "is_test", False):
        return None
    return (
        f"{school.name} is not marked as a test school, so nothing is removed. "
        f"A Super Admin marks it first with {TEST_SCHOOL_SCRIPT}."
    )


def super_admin_by_email(db, email: str | None):
    """The active Super Admin account with this email (matched lowercased, as
    sign-in matches it), or None."""
    from sqlalchemy import func

    from app.models import User

    cleaned = (email or "").strip().lower()
    if not cleaned:
        return None
    user = db.query(User).filter(func.lower(User.email) == cleaned).first()
    if user is None or user.role != "SUPER_ADMIN" or not user.is_active:
        return None
    return user


def not_a_super_admin_message(email: str | None) -> str:
    if not (email or "").strip():
        return "--apply needs --by with the email of an active Super Admin account. Nothing written."
    return (
        f"--apply needs --by with the email of an active Super Admin account; "
        f"{email.strip()} is not one. Nothing written."
    )
