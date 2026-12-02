"""Report whether the teacher-assignment table is ready for #275's index.

READ-ONLY. This script never writes: it runs its SELECTs inside a read-only
transaction and rolls back.

    python scripts/report_teacher_assignment_state.py

Run it from backend/ with DATABASE_URL set to the production database's
External connection string, BEFORE the #275 migration ships.

WHAT IT LISTS

  A. A section and subject with more than one current teacher (rows with no
     end date), counting sections that differ only by letter case or spaces
     as one. The migration's unique index would refuse to build on these,
     and the deploy would stop with the old code still serving.
  B. Deactivated teachers who still hold current classes: the freeze #273
     fixes. Each is tidied after the ship on the People page: Reactivate the
     teacher, then Deactivate and confirm ending their classes. Between the
     two clicks the account is active and can sign in, so do the two
     together.
  C. Current rows whose section is not stored trimmed and in upper case.
     The service and the importer store it that way from now on, so a
     current "a" would sit beside a new "A" and the index would not see
     them as one section. Ended rows are left as they are: they only decide
     what an earlier teacher may still read, and their records match them.

A and C must both be empty before the migration ships. B may have entries.

It prints school names, class labels ("5A Mathematics") and teacher codes.
No names, emails or phone numbers.

Exit code: 0 when A and C are empty, 1 otherwise.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func, text

from app.database import SessionLocal
from app.models import BoardCourse, ClassLevel, School, Teacher, TeacherSectionAssignment, User


def collect(db) -> dict:
    """The three lists, as plain dicts. Split from main() for the tests."""
    tsa = TeacherSectionAssignment
    folded = func.upper(func.trim(tsa.section))

    duplicates = [
        {"school": school, "section": f"{level}{section} {course}", "openRows": n}
        for school, level, section, course, n in (
            db.query(School.name, ClassLevel.code, folded, BoardCourse.display_name, func.count(tsa.id))
            .join(School, School.id == tsa.school_id)
            .join(ClassLevel, ClassLevel.id == tsa.class_level_id)
            .join(BoardCourse, BoardCourse.id == tsa.board_course_id)
            .filter(tsa.end_date.is_(None))
            .group_by(School.name, tsa.school_id, ClassLevel.code, tsa.class_level_id, folded, BoardCourse.display_name, tsa.board_course_id)
            .having(func.count(tsa.id) > 1)
            .order_by(School.name, ClassLevel.code, folded)
            .all()
        )
    ]

    inactive_holders = [
        {"school": school, "teacherCode": code, "openRows": n}
        for school, code, n in (
            db.query(School.name, Teacher.teacher_code, func.count(tsa.id))
            .join(Teacher, Teacher.id == tsa.teacher_id)
            .join(User, User.id == Teacher.user_id)
            .join(School, School.id == tsa.school_id)
            .filter(tsa.end_date.is_(None), (Teacher.is_active.isnot(True)) | (User.is_active.isnot(True)))
            .group_by(School.name, Teacher.teacher_code)
            .order_by(School.name, Teacher.teacher_code)
            .all()
        )
    ]

    unnormal = [
        {"school": school, "section": f"{level}[{section}] {course}"}
        for school, level, section, course in (
            db.query(School.name, ClassLevel.code, tsa.section, BoardCourse.display_name)
            .join(School, School.id == tsa.school_id)
            .join(ClassLevel, ClassLevel.id == tsa.class_level_id)
            .join(BoardCourse, BoardCourse.id == tsa.board_course_id)
            .filter(tsa.end_date.is_(None), tsa.section != folded)
            .order_by(School.name, ClassLevel.code, tsa.section)
            .all()
        )
    ]

    totals = {
        "rows": db.query(func.count(tsa.id)).scalar() or 0,
        "current": db.query(func.count(tsa.id)).filter(tsa.end_date.is_(None)).scalar() or 0,
    }
    return {"duplicates": duplicates, "inactiveHolders": inactive_holders, "unnormalSections": unnormal, "totals": totals}


def main() -> int:
    db = SessionLocal()
    try:
        if db.bind.dialect.name == "postgresql":
            db.execute(text("SET TRANSACTION READ ONLY"))
        found = collect(db)
    finally:
        db.rollback()
        db.close()

    t = found["totals"]
    print(f"Teacher assignments: {t['rows']} rows, {t['current']} current.\n")

    print("A. Sections with more than one current teacher (must be empty):")
    for d in found["duplicates"]:
        print(f"   {d['school']}: {d['section']} -- {d['openRows']} current rows")
    if not found["duplicates"]:
        print("   none")

    print("\nB. Deactivated teachers still holding current classes (after the ship: Reactivate, then Deactivate and confirm):")
    for d in found["inactiveHolders"]:
        print(f"   {d['school']}: {d['teacherCode']} -- {d['openRows']} class(es)")
    if not found["inactiveHolders"]:
        print("   none")

    print("\nC. Current sections not stored trimmed and upper case (must be empty):")
    for d in found["unnormalSections"]:
        print(f"   {d['school']}: {d['section']}")
    if not found["unnormalSections"]:
        print("   none")

    ready = not found["duplicates"] and not found["unnormalSections"]
    print("\nREADY for the #275 migration." if ready else "\nNOT READY: A or C has entries. Send this output to Claude; do not ship.")
    return 0 if ready else 1


if __name__ == "__main__":
    sys.exit(main())
