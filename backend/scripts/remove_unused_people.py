"""Removes the teachers and students of one school who have never used Krama (#242).

For a test school whose people were uploaded wrongly and should be uploaded again.
Read-only unless --apply (then it needs --by and asks YES).

    python scripts/remove_unused_people.py --school "Krama Demo School"
    python scripts/remove_unused_people.py --school "Krama Demo School" --by you@example.com --apply
    python scripts/remove_unused_people.py --school "Krama Demo School" --even-if-used --by you@example.com --apply
    python scripts/remove_unused_people.py --school "ABC Public School" --codes "STU-ABCP-0013,STU-ABCP-0014" --expect 2

--codes (8 Dec 2026) limits everything to the teachers and students with those sign-in
codes: each must be found at the school, --expect must match how many are listed,
and the "has used Krama" check and --even-if-used apply to those people only. Quote
the list: PowerShell can split an unquoted comma list into separate arguments.
--expect is binding in every mode: if the number about to be removed differs,
nothing is written.

Only a school marked as a test school is ever touched (#251, A-017): any other is
refused before anything is read, whatever the options. A Super Admin marks one
with scripts/mark_test_school.py. --by is the email of the active Super Admin
account the removal is recorded against.

Only teachers and students are ever touched, never an admin. A person is removed
only if they have never signed in (no session, no password of their own, no last
activity) and have no practice given to them. If any person of the school
has used Krama the script lists them and removes nobody, so it cannot be used on
a school in real use. Their audit-trail rows stay, with the person's link cleared.

Run from backend/ with ENVIRONMENT=development and DATABASE_URL set, as for the
other scripts.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def find_people(db, school):
    from app.models import Student, Teacher, User

    teachers = db.query(Teacher, User).join(User, User.id == Teacher.user_id).filter(Teacher.school_id == school.id).all()
    students = db.query(Student, User).join(User, User.id == Student.user_id).filter(Student.school_id == school.id).all()
    return teachers, students


def used_reasons(db, teachers, students) -> list[str]:
    """Why somebody can't be removed: a sign-in, or any work recorded for them."""
    from sqlalchemy import func

    from app.models import AssignmentTarget, UserSession

    reasons = []
    for person, user in [*teachers, *students]:
        if user.last_active_at is not None:
            reasons.append(f"{user.full_name} has signed in.")
        elif user.password_changed_at is not None:
            # A reset or a code change (8 Dec 2026) sets a new password
            # without the person ever signing in, so say what is known.
            reasons.append(f"{user.full_name} has signed in or been given a new password.")
        elif db.query(func.count(UserSession.id)).filter(UserSession.user_id == user.id).scalar():
            reasons.append(f"{user.full_name} has a session on record.")
    for student, user in students:
        if db.query(func.count(AssignmentTarget.id)).filter(AssignmentTarget.student_id == student.id).scalar():
            reasons.append(f"{user.full_name} has been given practice.")
    return reasons


def remove_people(db, school, teachers, students, *, operator_id=None, even_if_used=False, only_listed=False) -> dict:
    """Deletes them in one transaction (the caller commits). Returns the counts."""
    from sqlalchemy import update

    from app.models import (
        Assignment,
        AuditLog,
        Chapter,
        LearningActivity,
        Student,
        Teacher,
        TeacherSectionAssignment,
        User,
        UserSession,
    )
    from app.services.attachment_service import drop_attachments
    from app.services.audit_service import log_audit_event

    user_ids = [u.id for _p, u in [*teachers, *students]]
    student_ids = [s.id for s, _u in students]
    teacher_ids = [t.id for t, _u in teachers]
    if user_ids:
        db.execute(update(AuditLog).where(AuditLog.user_id.in_(user_ids)).values(user_id=None))
        # Four links to a person's account have no ON DELETE in the schema
        # (migrations 1c1e826a3e7d, 79da5c54ff2a), so Postgres refuses to remove
        # a teacher who set practice, or a student who started self-practice,
        # until they are let go. The assignment, practice set or chapter stays;
        # it just no longer names who made it.
        db.execute(
            update(Assignment).where(Assignment.assigned_by_user_id.in_(user_ids)).values(assigned_by_user_id=None)
        )
        db.execute(update(LearningActivity).where(LearningActivity.created_by.in_(user_ids)).values(created_by=None))
        db.execute(update(Chapter).where(Chapter.created_by.in_(user_ids)).values(created_by=None))
        db.execute(update(Chapter).where(Chapter.updated_by.in_(user_ids)).values(updated_by=None))
    files = file_bytes = 0
    if student_ids:
        # Their uploaded PDFs first, bytes and all (A-009): removing the
        # students cascades to the file records but would leave the bytes.
        files, file_bytes = drop_attachments(db, student_ids=student_ids)
        db.execute(update(AuditLog).where(AuditLog.student_id.in_(student_ids)).values(student_id=None))
        db.query(Student).filter(Student.id.in_(student_ids)).delete(synchronize_session=False)
    if teacher_ids:
        db.query(TeacherSectionAssignment).filter(TeacherSectionAssignment.teacher_id.in_(teacher_ids)).delete(
            synchronize_session=False
        )
        db.query(Teacher).filter(Teacher.id.in_(teacher_ids)).delete(synchronize_session=False)
    if user_ids:
        db.query(UserSession).filter(UserSession.user_id.in_(user_ids)).delete(synchronize_session=False)
        db.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False)
    # Built by json.dumps (log_audit_event), not by string formatting: a school
    # name with a quote in it used to make the row unreadable (A-017).
    log_audit_event(
        db,
        "school.unused_people_removed",
        user_id=operator_id,
        details={
            "schoolId": school.id,
            "school": school.name,
            "teachers": len(teacher_ids),
            "students": len(student_ids),
            "files": files,
            "fileBytes": file_bytes,
            "evenIfUsed": even_if_used,
            "onlyListed": only_listed,
            "via": "remove_unused_people.py",
        },
    )
    return {"teachers": len(teacher_ids), "students": len(student_ids), "files": files}


def practice_still_set(db, school) -> list[str]:
    """The classes and sections of the school that still have practice set:
    removing people leaves the assignments themselves in place."""
    from sqlalchemy import func

    from app.models import Assignment

    rows = (
        db.query(Assignment.class_name, Assignment.section, func.count(Assignment.id))
        .filter(Assignment.school_id == school.id)
        .group_by(Assignment.class_name, Assignment.section)
        .all()
    )
    return [
        f"class {c if c is not None else '-'}, section {s if s is not None else '-'}: {n} set"
        for c, s, n in sorted(rows, key=lambda r: (r[0] or "", r[1] or ""))
    ]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--school", required=True, help="the school's exact name")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--even-if-used",
        action="store_true",
        help="also remove people who have signed in: their practice, sessions, marks and uploaded PDFs go too",
    )
    parser.add_argument("--by", default=None, help="your Super Admin account's email (needed with --apply)")
    parser.add_argument(
        "--codes",
        default=None,
        help="only these teachers and students, by sign-in code, comma-separated (needs --expect)",
    )
    parser.add_argument("--expect", type=int, default=None, help="with --codes: how many people the codes name")
    args = parser.parse_args()

    from app.database import SessionLocal, engine
    from app.models import School
    from scripts.apply_answer_units import mask_database_url
    from scripts.operator_guard import not_a_super_admin_message, not_a_test_school_message, super_admin_by_email

    print(f"Target database: {mask_database_url(str(engine.url))}")
    if "sqlite" in str(engine.url):
        print("WARNING: DATABASE_URL is not set (or points at SQLite) -- this is not production.")
    db = SessionLocal()
    try:
        schools = db.query(School).filter(School.name == args.school).all()
        if len(schools) != 1:
            print(f'Expected exactly one school named "{args.school}", found {len(schools)}. Nothing written.')
            return 1
        school = schools[0]
        refusal = not_a_test_school_message(school)
        if refusal:
            print(refusal)
            return 1
        teachers, students = find_people(db, school)
        if args.codes is not None:
            # Only the people listed (8 Dec 2026, for removing the throwaway
            # children of a live check). Every listed code must be found at
            # this school, the count must be the one expected, and the "has
            # used Krama" check -- and --even-if-used -- apply to them alone,
            # so dropping a flag can never widen this to the whole school.
            wanted = list(dict.fromkeys(c.strip().upper() for c in args.codes.split(",") if c.strip()))
            if not wanted:
                print("--codes names nobody. Nothing written.")
                return 1
            if args.expect is None:
                print("--codes needs --expect with the number of people it names. Nothing written.")
                return 1
            if len(wanted) != args.expect:
                print(f"--codes names {len(wanted)} people, but expected {args.expect}. Nothing written.")
                return 1
            teachers = [(t, u) for t, u in teachers if (t.teacher_code or "").upper() in wanted]
            students = [(s, u) for s, u in students if (s.student_code or "").upper() in wanted]
            found = {(t.teacher_code or "").upper() for t, _u in teachers} | {
                (s.student_code or "").upper() for s, _u in students
            }
            missing = [c for c in wanted if c not in found]
            if missing:
                print(f"Not found at {school.name}: {', '.join(missing)}. Nothing written.")
                return 1
            print(f"Only the {len(wanted)} people listed by --codes.")
        print(f"{school.name} ({school.board}): {len(teachers)} teachers, {len(students)} students.")
        reasons = used_reasons(db, teachers, students)
        if reasons and not args.even_if_used:
            print("These people have used Krama, so nobody is removed:")
            for r in reasons:
                print("  -", r)
            print("To empty this test school anyway, add --even-if-used.")
            return 1
        if reasons:
            print("These people have used Krama; their practice, sessions and marks will be removed with them:")
            for r in reasons:
                print("  -", r)
        if not (teachers or students):
            print("Nobody to remove.")
            return 0
        if args.expect is not None and len(teachers) + len(students) != args.expect:
            # Binding with or without --codes: a command that lost its --codes
            # would otherwise reach the whole school behind one YES.
            print(
                f"This would remove {len(teachers) + len(students)} people, but expected {args.expect}. "
                "Nothing written."
            )
            return 1
        for t, u in teachers:
            print(f"  teacher: {u.full_name} ({t.teacher_code})")
        for s, u in students:
            print(f"  student: {u.full_name} ({s.student_code}, {s.class_name or '-'}{s.section or ''})")
        if not args.apply:
            print("\nREAD ONLY: to remove them, add --by and your Super Admin email, then --apply")
            print("(for example: --by you@example.com --apply).")
            return 0
        operator = super_admin_by_email(db, args.by)
        if operator is None:
            print(not_a_super_admin_message(args.by))
            return 1
        total = len(teachers) + len(students)
        if input(f"\nRemove these {total} {'person' if total == 1 else 'people'} for good? Type YES: ").strip() != "YES":
            print("Cancelled; nothing written.")
            return 0
        from sqlalchemy.exc import SQLAlchemyError

        try:
            counts = remove_people(
                db, school, teachers, students, operator_id=operator.id, even_if_used=bool(reasons),
                only_listed=args.codes is not None,
            )
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            first = str(getattr(exc, "orig", exc)).strip().splitlines()[0][:200]
            print(f"Nothing was removed: the database refused the change ({first}).")
            return 1
        print(f"Done: removed {counts['teachers']} teachers and {counts['students']} students.")
        print(f"Their uploaded PDFs removed with them: {counts['files']}.")
        # Not after --codes (NEW-P4B2-9): the school's practice is its own and
        # stays; the hint is for emptying a whole test school.
        left = practice_still_set(db, school) if args.codes is None else []
        if left:
            print("Practice is still set for the school (the assignments stay when people are removed):")
            for line in left:
                print("  -", line)
            print("Remove it per class and section with scripts/remove_test_assignments.py.")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
