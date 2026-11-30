"""Removes the teachers and students of one school who have never used Krama (#242).

For a test school whose people were uploaded wrongly and should be uploaded again.
Read-only unless --apply (then it needs --by and asks YES).

    python scripts/remove_unused_people.py --school "Krama Demo School"
    python scripts/remove_unused_people.py --school "Krama Demo School" --by you@example.com --apply
    python scripts/remove_unused_people.py --school "Krama Demo School" --even-if-used --by you@example.com --apply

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
        if user.last_active_at is not None or user.password_changed_at is not None:
            reasons.append(f"{user.full_name} has signed in.")
        elif db.query(func.count(UserSession.id)).filter(UserSession.user_id == user.id).scalar():
            reasons.append(f"{user.full_name} has a session on record.")
    for student, user in students:
        if db.query(func.count(AssignmentTarget.id)).filter(AssignmentTarget.student_id == student.id).scalar():
            reasons.append(f"{user.full_name} has been given practice.")
    return reasons


def remove_people(db, school, teachers, students, *, operator_id=None, even_if_used=False) -> dict:
    """Deletes them in one transaction (the caller commits). Returns the counts."""
    from sqlalchemy import update

    from app.models import AuditLog, Student, Teacher, TeacherSectionAssignment, User, UserSession
    from app.services.audit_service import log_audit_event

    user_ids = [u.id for _p, u in [*teachers, *students]]
    student_ids = [s.id for s, _u in students]
    teacher_ids = [t.id for t, _u in teachers]
    if user_ids:
        db.execute(update(AuditLog).where(AuditLog.user_id.in_(user_ids)).values(user_id=None))
    if student_ids:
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
            "evenIfUsed": even_if_used,
            "via": "remove_unused_people.py",
        },
    )
    return {"teachers": len(teacher_ids), "students": len(student_ids)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--school", required=True, help="the school's exact name")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--even-if-used",
        action="store_true",
        help="also remove people who have signed in: their practice, sessions and marks go too",
    )
    parser.add_argument("--by", default=None, help="your Super Admin account's email (needed with --apply)")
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
        for _t, u in teachers:
            print("  teacher:", u.full_name)
        for s, u in students:
            print(f"  student: {u.full_name} ({s.class_name or '-'}{s.section or ''})")
        if not args.apply:
            print("\nREAD ONLY: add --by <your Super Admin email> --apply to remove them.")
            return 0
        operator = super_admin_by_email(db, args.by)
        if operator is None:
            print(not_a_super_admin_message(args.by))
            return 1
        if input("\nRemove these people for good? Type YES: ").strip() != "YES":
            print("Cancelled; nothing written.")
            return 0
        counts = remove_people(
            db, school, teachers, students, operator_id=operator.id, even_if_used=bool(reasons)
        )
        db.commit()
        print(f"Done: removed {counts['teachers']} teachers and {counts['students']} students.")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
