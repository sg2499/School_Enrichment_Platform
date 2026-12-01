"""Marks a school as a test school, or removes the mark (#251, 30 Nov 2026).

The destructive scripts (remove_unused_people.py, remove_test_assignments.py)
refuse any school that isn't marked. Every school starts unmarked, so it is
treated as real until a Super Admin marks it here. The mark changes nothing the
school's own people see.

    python scripts/mark_test_school.py                                   (lists every school)
    python scripts/mark_test_school.py --school "Krama Demo School"      (read only)
    python scripts/mark_test_school.py --school "Krama Demo School" --by you@example.com --apply
    python scripts/mark_test_school.py --school "Krama Demo School" --unmark --by you@example.com --apply

--school takes the name exactly as the list prints it. --apply needs --by with the
email of an active Super Admin account, and asks YES. The change and the audit
event (platform.school_test_mark_changed, naming that Super Admin) are written in
one commit. Marking a school that is already marked writes nothing.

Run from backend/ with ENVIRONMENT=development and DATABASE_URL set, as for the
other scripts.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _label(is_test: bool) -> str:
    return "a test school" if is_test else "not a test school"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--school", default=None, help="the school's exact name, as the list prints it")
    parser.add_argument("--unmark", action="store_true", help="remove the mark instead of setting it")
    parser.add_argument("--by", default=None, help="your Super Admin account's email (needed with --apply)")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    from app.database import SessionLocal, engine
    from app.models import School
    from app.services.audit_service import log_audit_event
    from scripts.apply_answer_units import mask_database_url
    from scripts.operator_guard import not_a_super_admin_message, super_admin_by_email

    print(f"Target database: {mask_database_url(str(engine.url))}")
    if "sqlite" in str(engine.url):
        print("WARNING: DATABASE_URL is not set (or points at SQLite) -- this is not production.")
    db = SessionLocal()
    try:
        if args.school is None:
            schools = db.query(School).order_by(School.name).all()
            print(f"{len(schools)} schools:")
            for s in schools:
                active = "active" if s.is_active else "inactive"
                print(f'  "{s.name}" -- {s.board or "-"}, {s.city or "-"}, {active}, {_label(s.is_test)}')
            print('\nTo mark one, add --school with the name exactly as above, then --by with your Super Admin')
            print('email, then --apply. For example: --school "Krama Demo School" --by you@example.com --apply')
            return 0

        schools = db.query(School).filter(School.name == args.school).all()
        if len(schools) != 1:
            print(f'Expected exactly one school named "{args.school}", found {len(schools)}. Nothing written.')
            print("Run without --school to list every school's exact name.")
            return 1
        school = schools[0]
        want = not args.unmark
        print(f"{school.name} ({school.board or '-'}, {school.city or '-'}) is {_label(school.is_test)}.")
        if school.is_test == want:
            print(f"It is already {_label(want)}. Nothing to change.")
            return 0
        print(f"Change: it becomes {_label(want)}.")
        if not args.apply:
            print("\nREAD ONLY: to make the change, add --by and your Super Admin email, then --apply")
            print("(for example: --by you@example.com --apply).")
            return 0
        operator = super_admin_by_email(db, args.by)
        if operator is None:
            print(not_a_super_admin_message(args.by))
            return 1
        if input(f"\nMake {school.name} {_label(want)}? Type YES: ").strip() != "YES":
            print("Cancelled; nothing written.")
            return 0
        was = school.is_test
        school.is_test = want
        log_audit_event(
            db,
            "platform.school_test_mark_changed",
            user_id=operator.id,
            details={
                "schoolId": school.id,
                "schoolName": school.name,
                "isTest": want,
                "was": was,
                "via": "mark_test_school.py",
            },
        )
        db.commit()
        print(f"Done: {school.name} is now {_label(want)}. Recorded against {operator.email}.")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
