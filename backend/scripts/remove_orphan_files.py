"""Removes uploaded files that no answer names any more (A-009, Phase 3 Group 4, 3 Dec 2026).

A child's PDF is two things: a record on the answer (answer_attachments) and
the bytes (stored_files, for the default database storage). The bytes have no
link to their owner, so before Phase 3 deleting a mock paper, or removing a
test school's people with remove_unused_people.py --even-if-used, removed the
records and left the bytes behind for good. Those deletes now take the bytes
too (attachment_service.drop_attachments); this script clears what was left
before that.

Read-only unless --apply (then it needs --by and asks YES):

    python scripts/remove_orphan_files.py
    python scripts/remove_orphan_files.py --by you@example.com --apply

What it removes: a stored_files row whose key is an answer file's
("answers/...") and that no answer_attachments row names, and only one more
than an hour old (an upload saves its bytes and its record in one
transaction, so a newer one is left for a later run, never guessed at).
Nothing else is ever touched. --by is the email of the active Super Admin
account the removal is recorded against; one audit row records how many
files went and their size.

The read-only run also reports the space each school's uploaded work takes
against its limit, and any student at 80 per cent or more of theirs, so the
limits (UPLOAD_STUDENT_BUDGET_MB, UPLOAD_SCHOOL_BUDGET_MB on Render) can be
raised before anyone is refused.

Files kept in a folder (FILE_STORAGE=local, development only) are not swept.

Run from backend/ with ENVIRONMENT=development and DATABASE_URL set, as for the
other scripts.
"""
import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

MIN_AGE = timedelta(hours=1)
KEY_PREFIX = "answers/"
WARN_SHARE = 0.8


def _aware(value):
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _unnamed(db):
    """stored_files rows of answer files that no record names, without their bytes."""
    from sqlalchemy import exists, func

    from app.models import AnswerAttachment, StoredFile

    return (
        db.query(StoredFile.key, StoredFile.created_at, func.length(StoredFile.data))
        .filter(StoredFile.key.like(KEY_PREFIX + "%"))
        .filter(~exists().where(AnswerAttachment.storage_key == StoredFile.key))
        .order_by(StoredFile.created_at)
    )


def find_orphans(db, now: datetime | None = None) -> tuple[list[tuple[str, datetime | None, int]], int]:
    """(the orphans old enough to remove, as (key, created, bytes); how many
    newer ones were left for a later run)."""
    cutoff = (now or datetime.now(timezone.utc)) - MIN_AGE
    old, young = [], 0
    for key, created, size in _unnamed(db).all():
        made = _aware(created)
        if made is not None and made > cutoff:
            young += 1
        else:
            old.append((key, made, int(size or 0)))
    return old, young


def remove_orphans(db, keys: list[str], *, operator_id=None) -> tuple[int, int]:
    """Deletes these stored files, each only if still unnamed (the caller
    commits). Returns (files, bytes)."""
    from sqlalchemy import exists, func

    from app.models import AnswerAttachment, StoredFile
    from app.services.audit_service import log_audit_event

    files = total = 0
    for start in range(0, len(keys), 200):
        batch = keys[start:start + 200]
        still = (
            StoredFile.key.in_(batch),
            ~exists().where(AnswerAttachment.storage_key == StoredFile.key),
        )
        total += int(db.query(func.coalesce(func.sum(func.length(StoredFile.data)), 0)).filter(*still).scalar() or 0)
        files += db.query(StoredFile).filter(*still).delete(synchronize_session=False)
    log_audit_event(
        db,
        "platform.orphan_files_removed",
        user_id=operator_id,
        details={"files": files, "bytes": total, "via": "remove_orphan_files.py"},
    )
    return files, total


def _mb(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MB"


def space_report(db) -> list[str]:
    """Each school's uploaded work against its limit, and any student at 80
    per cent or more of theirs (by sign-in code, no names)."""
    from sqlalchemy import func

    from app.models import AnswerAttachment, School, Student
    from app.services import attachment_service

    lines = []
    by_school = attachment_service.stored_bytes_by_school(db)
    for school in db.query(School).order_by(School.name).all():
        used = by_school.get(school.id, 0)
        share = used / attachment_service.SCHOOL_BUDGET_BYTES
        flag = "  <- 80% or more of its limit" if share >= WARN_SHARE else ""
        lines.append(f"  {school.name}: {_mb(used)} of {_mb(attachment_service.SCHOOL_BUDGET_BYTES)}{flag}")
    near = (
        db.query(Student.student_code, func.sum(AnswerAttachment.size_bytes))
        .join(Student, Student.id == AnswerAttachment.student_id)
        .group_by(Student.student_code)
        .having(func.sum(AnswerAttachment.size_bytes) >= WARN_SHARE * attachment_service.STUDENT_BUDGET_BYTES)
        .all()
    )
    if near:
        lines.append(f"Students at 80% or more of their {_mb(attachment_service.STUDENT_BUDGET_BYTES)} limit:")
        lines.extend(f"  {code}: {_mb(int(used))}" for code, used in sorted(near))
    else:
        lines.append(f"No student is at 80% or more of their {_mb(attachment_service.STUDENT_BUDGET_BYTES)} limit.")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--by", default=None, help="your Super Admin account's email (needed with --apply)")
    args = parser.parse_args()

    from sqlalchemy import func

    from app.database import SessionLocal, engine
    from app.models import StoredFile
    from scripts.apply_answer_units import mask_database_url
    from scripts.operator_guard import not_a_super_admin_message, super_admin_by_email

    print(f"Target database: {mask_database_url(str(engine.url))}")
    if "sqlite" in str(engine.url):
        print("WARNING: DATABASE_URL is not set (or points at SQLite) -- this is not production.")
    db = SessionLocal()
    try:
        count, size = db.query(func.count(StoredFile.key), func.coalesce(func.sum(func.length(StoredFile.data)), 0)).one()
        print(f"Stored files: {count}, {_mb(int(size or 0))}.")
        print("Uploaded work by school:")
        for line in space_report(db):
            print(line)
        orphans, young = find_orphans(db)
        orphan_bytes = sum(size for _k, _c, size in orphans)
        print(f"\nFiles no answer names: {len(orphans)}, {_mb(orphan_bytes)}.")
        for key, created, size in orphans[:20]:
            print(f"  {key}  {created.isoformat() if created else 'date unknown'}  {_mb(size)}")
        if len(orphans) > 20:
            print(f"  ... and {len(orphans) - 20} more.")
        if young:
            print(f"{young} newer than an hour are left for a later run.")
        if not orphans:
            print("Nothing to remove.")
            return 0
        if not args.apply:
            print("\nREAD ONLY: to remove them, add --by and your Super Admin email, then --apply")
            print("(for example: --by you@example.com --apply).")
            return 0
        operator = super_admin_by_email(db, args.by)
        if operator is None:
            print(not_a_super_admin_message(args.by))
            return 1
        if input(f"\nRemove these {len(orphans)} files for good? Type YES: ").strip() != "YES":
            print("Cancelled; nothing written.")
            return 0
        from sqlalchemy.exc import SQLAlchemyError

        try:
            files, removed = remove_orphans(db, [key for key, _c, _s in orphans], operator_id=operator.id)
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            first = str(getattr(exc, "orig", exc)).strip().splitlines()[0][:200]
            print(f"Nothing was removed: the database refused the change ({first}).")
            return 1
        print(f"Done: removed {files} files, {_mb(removed)}.")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
