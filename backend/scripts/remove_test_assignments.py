"""Removes the practice given to one section of a TEST school, with every attempt on it (#247).

For the three open test assignments left in ICSE Class 7 section A and the attempts
the test student made on them. Read-only unless --apply (then it needs --by and
asks YES).

    python scripts/remove_test_assignments.py --school "Krama ICSE School" --class-name 7 --section A
    python scripts/remove_test_assignments.py --school "Krama ICSE School" --class-name 7 --section A --by you@example.com --apply

--class-name is required (A-018): without it, section A meant section A of every
class. Give it as the report prints it; "-" means practice set with no class, and
--section - practice set with no section (an admin's pick of students). A class
with nothing to remove lists the classes that have.

Removes, for that school and section only: the assignments, their targets, every
attempt on them with its answers, marks and attached PDFs. Students, teachers,
sections, practice sets and questions stay. The audit trail keeps one row with the
counts and the Super Admin named by --by.

Only a school marked as a test school is ever touched (#251, A-018): any other is
refused before anything is read. A Super Admin marks one with
scripts/mark_test_school.py. It also still refuses a school that has a report card
or weekly report issued, marked or not.

Run from backend/ with ENVIRONMENT=development and DATABASE_URL set, as for the
other scripts.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


NO_CLASS = "-"


def _section_filter(section: str):
    """'-' is practice set with no section (an admin's pick of students)."""
    from app.models import Assignment

    return Assignment.section.is_(None) if section == NO_CLASS else Assignment.section == section


def find_assignments(db, school, section: str, class_name: str):
    """The section's practice in one class; "-" is practice with no class, or
    no section."""
    from app.models import Assignment

    query = db.query(Assignment).filter(Assignment.school_id == school.id, _section_filter(section))
    if class_name == NO_CLASS:
        query = query.filter(Assignment.class_name.is_(None))
    else:
        query = query.filter(Assignment.class_name == class_name)
    return query.order_by(Assignment.created_at).all()


def classes_with_practice(db, school, section: str) -> list[str]:
    """Every class (as --class-name takes it) that has practice in this section."""
    from app.models import Assignment

    rows = (
        db.query(Assignment.class_name)
        .filter(Assignment.school_id == school.id, _section_filter(section))
        .distinct()
        .all()
    )
    return sorted(c if c is not None else NO_CLASS for (c,) in rows)


def describe(db, assignments) -> list[dict]:

    from app.models import AssignmentTarget, Attempt, Student, User

    rows = []
    for a in assignments:
        targets = db.query(AssignmentTarget).filter(AssignmentTarget.assignment_id == a.id).all()
        target_ids = [t.id for t in targets]
        attempts = (
            db.query(Attempt).filter(Attempt.assignment_target_id.in_(target_ids)).all() if target_ids else []
        )
        names = []
        for t in targets:
            student = db.query(Student).filter(Student.id == t.student_id).one_or_none()
            user = db.query(User).filter(User.id == student.user_id).one_or_none() if student else None
            names.append(user.full_name if user else "?")
        rows.append(
            {
                "assignment": a,
                "title": a.learning_activity.title if a.learning_activity else "?",
                "class_name": a.class_name or "-",
                "status": a.status,
                "targets": len(targets),
                "students": ", ".join(sorted(set(names)))[:80],
                "attempts": len(attempts),
                "scores": ", ".join(f"{x.attempt_number}:{x.status}" for x in attempts),
            }
        )
    return rows


def issued_records(db, school) -> list[str]:
    """Report cards or weekly reports issued for the school: a sign it is not a test school."""
    from app.models import ReportCardIssue, WeeklyReportIssue

    found = []
    for model, label in ((ReportCardIssue, "report cards"), (WeeklyReportIssue, "weekly reports")):
        if db.query(model).filter(model.school_id == school.id).count():
            found.append(label)
    return found


def remove(db, school, section: str, assignments, *, class_name=None, operator_id=None) -> dict:
    from app.models import (
        AnswerAttachment,
        Assignment,
        AssignmentTarget,
        Attempt,
        AttemptAnswer,
        Evaluation,
        StoredFile,
    )
    from app.services.audit_service import log_audit_event

    a_ids = [a.id for a in assignments]
    target_ids = [t for (t,) in db.query(AssignmentTarget.id).filter(AssignmentTarget.assignment_id.in_(a_ids)).all()]
    attempt_ids = (
        [x for (x,) in db.query(Attempt.id).filter(Attempt.assignment_target_id.in_(target_ids)).all()] if target_ids else []
    )
    answer_ids = (
        [x for (x,) in db.query(AttemptAnswer.id).filter(AttemptAnswer.attempt_id.in_(attempt_ids)).all()]
        if attempt_ids
        else []
    )
    files = 0
    if answer_ids:
        atts = db.query(AnswerAttachment).filter(AnswerAttachment.attempt_answer_id.in_(answer_ids)).all()
        for att in atts:
            if att.storage_backend == "database":
                db.query(StoredFile).filter(StoredFile.key == att.storage_key).delete(synchronize_session=False)
            files += 1
            db.delete(att)
        db.flush()
        db.query(AttemptAnswer).filter(AttemptAnswer.id.in_(answer_ids)).delete(synchronize_session=False)
    if attempt_ids:
        db.query(Evaluation).filter(Evaluation.attempt_id.in_(attempt_ids)).delete(synchronize_session=False)
        db.query(Attempt).filter(Attempt.id.in_(attempt_ids)).delete(synchronize_session=False)
    if target_ids:
        db.query(AssignmentTarget).filter(AssignmentTarget.id.in_(target_ids)).delete(synchronize_session=False)
    db.query(Assignment).filter(Assignment.id.in_(a_ids)).delete(synchronize_session=False)
    counts = {
        "assignments": len(a_ids),
        "targets": len(target_ids),
        "attempts": len(attempt_ids),
        "answers": len(answer_ids),
        "pdfs": files,
    }
    log_audit_event(
        db,
        "school.test_assignments_removed",
        user_id=operator_id,
        details={
            "schoolId": school.id,
            "school": school.name,
            "className": class_name,
            "section": section,
            **counts,
            "via": "remove_test_assignments.py",
        },
    )
    return counts


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--school", required=True, help="the school's exact name")
    parser.add_argument(
        "--section", required=True, help='the section letter, for example A; "-" for practice with no section'
    )
    parser.add_argument(
        "--class-name",
        required=True,
        help='the class, for example 7, as the report prints it; "-" for practice with no class',
    )
    parser.add_argument("--by", default=None, help="your Super Admin account's email (needed with --apply)")
    parser.add_argument("--apply", action="store_true")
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
        issued = issued_records(db, school)
        if issued:
            print(f"{school.name} has issued {' and '.join(issued)}, so it is not treated as a test school. Nothing written.")
            return 1
        class_name = args.class_name.strip()
        assignments = find_assignments(db, school, args.section, class_name)
        if not assignments:
            print(f"No practice is set for {school.name}, class {class_name}, section {args.section}. Nothing to remove.")
            others = classes_with_practice(db, school, args.section)
            if others:
                print(f"Classes with practice in section {args.section}: {', '.join(others)}")
            return 0
        rows = describe(db, assignments)
        print(f"{school.name} ({school.board}), class {class_name}, section {args.section}: {len(rows)} assignments")
        for r in rows:
            print(f"  - class {r['class_name']}: {r['title']} [{r['status']}] to {r['targets']} student(s) ({r['students']}); attempts {r['attempts']} ({r['scores']})")
        if not args.apply:
            print("\nREAD ONLY: to remove them, add --by and your Super Admin email, then --apply")
            print("(for example: --by you@example.com --apply).")
            return 0
        operator = super_admin_by_email(db, args.by)
        if operator is None:
            print(not_a_super_admin_message(args.by))
            return 1
        if input("\nRemove these assignments and every attempt on them for good? Type YES: ").strip() != "YES":
            print("Cancelled; nothing written.")
            return 0
        counts = remove(db, school, args.section, assignments, class_name=class_name, operator_id=operator.id)
        db.commit()
        print("Done: removed " + ", ".join(f"{v} {k}" for k, v in counts.items()) + ".")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
