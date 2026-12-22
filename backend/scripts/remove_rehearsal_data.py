"""Removes what the Phase 6 rehearsal (18 to 21 Dec 2026) left on the two test schools. IRREVERSIBLE.

Read only by default: it lists every row that would go and prints a code.

    python scripts/remove_rehearsal_data.py
    python scripts/remove_rehearsal_data.py --by you@example.com --code 123-abcd1234 --apply

WHAT IT REMOVES: exactly the ids in PLAN below, on ABC Public School and Krama
Demo School, and the rows that hang off them. There is no matching by title or
name to find anything; what is written beside an id is only checked against it.
His yes to the list: 22 Dec 2026 (claude/PLAN_P6_F5_CLEANUP_22DEC.md).

WHAT IT KEEPS: everything else. The activity log stays; rows by an account that
is removed lose the link to it. ABC's Application A (19 Nov) and the Demo
School's weekly report for 9 to 15 Nov were there before the rehearsal.

HOW IT PROTECTS ITSELF
  * Both schools must be marked as test schools, and every row that names a
    school must name the right one. The mark alone would not be enough: every
    school had it when this was written.
  * What hangs off each row is worked out from the schema's own foreign keys,
    not from a list somebody remembered. A table PLAN does not name, or a count
    that differs from what the app showed, stops the whole run.
  * --code names the exact rows of the read-only run. If one row has come or
    gone since, --apply refuses.
  * A record of every removed row, PDFs included, is written to your home folder
    first, outside the repo. It holds test children's work: delete it when you
    no longer want a way back. Passwords, two-factor secrets and sessions are
    left out of it.
  * One transaction. Afterwards every table is counted again: if anything other
    than the listed rows went, all of it is rolled back.

Run from backend/ with ENVIRONMENT=development and DATABASE_URL set, as for the
other scripts.
"""
import argparse
import base64
import hashlib
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

REPO_ROOT = Path(__file__).resolve().parents[2]
REASON = "Phase 6 rehearsal clean-up"
REHEARSAL_BEGAN = date(2026, 12, 18)
CLASS_5 = "51e3d19d-32f9-4b4e-a1b6-e1254a25e7d3"

# ids and sign-in codes only: no child's name belongs in the repository.
PLAN = [
    {
        "school": "98d3d23a-34f2-409a-a59a-55d3efbc621a",
        "name": "ABC Public School",
        "practice": [  # class 5, section A
            "052fff38-a5cf-46b1-b62e-f208c93b7955",
            "b56f2379-5056-4849-bd33-f106362b2b4e",
            "aef4ef43-a431-4cbc-ad19-40031f13fa94",
        ],
        "weekly_issues": [("7a69f864-4801-44ac-ac0f-fbdaa54c1a52", date(2026, 12, 14), "WITHDRAWN")],
        "weekly_notes": [("3520f3ad-2c64-4b58-929e-e3519abe12c7", CLASS_5, "A", date(2026, 12, 14), "Rehearsal T-7")],
        "years": [("ff99209e-c412-4528-a5cd-c3823477c5b0", "2026-27", True)],
        "class_rows": [("c62469f2-caba-4ac6-badb-2d54711d6b5d", "TCH-ABCP-0002", "Z", date(2026, 12, 18))],
        "teachers": [("ae52ab5e-61c8-4565-a412-fe050b045f53", "TCH-ABCP-0003")],
        "students": [  # two throwaway children from a live check on 15 Dec, never signed in
            ("66ce88fa-265e-4e70-8e4a-9f4f7bc40618", "STU-ABCP-0013"),
            ("da5e8433-90e9-4414-a11e-80d381187c86", "STU-ABCP-0014"),
        ],
        "admins": [],
        "papers": [],
        # A number is what the app showed on 22 Dec; None is a count the app
        # doesn't show, printed by the read-only run and held by --code.
        "expect": {
            "assignments": 3, "assignment_targets": 9, "attempts": 4,
            "attempt_answers": None, "evaluations": None, "answer_attachments": None,
            "weekly_report_issues": 1, "weekly_reports": 6, "weekly_report_notes": 1,
            "academic_years": 1, "report_settings": 1, "student_term_records": 1,
            "teacher_section_assignments": 4, "teachers": 1, "students": 2,
            "users": 3, "user_sessions": None, "sign_in_failures": None,
        },
    },
    {
        "school": "7a2b5f62-f9b4-48e7-be98-d28c69f7811e",
        "name": "Krama Demo School",
        "practice": [],
        "weekly_issues": [
            ("b4167af6-0309-4c45-9fca-3b480c9f4a17", date(2026, 12, 14), "ISSUED"),
            ("6c82d1a7-ca29-4fc8-8fde-c81304db1aba", date(2026, 12, 7), "WITHDRAWN"),
        ],
        "weekly_notes": [],
        "years": [("0b156fdc-cff5-4cae-aae3-aa438ed50728", "2027-28", False)],
        "class_rows": [],
        "teachers": [],
        "students": [],
        "admins": ["b7fd025c-5c46-436d-9b41-be8b1a8b577e"],
        "papers": [("7cbb5d5e-96a3-4197-afdd-87f113485e10", "Rehearsal Class Test 2 (Withdraw)")],
        "expect": {
            "weekly_report_issues": 2, "weekly_reports": 50, "academic_years": 1,
            "mock_papers": 1, "mock_paper_slots": None,
            "users": 1, "school_admins": 1, "user_sessions": None, "sign_in_failures": None,
        },
    },
]

# Links to an account that the schema keeps with no ON DELETE. The row stays
# and stops naming who did it, as in remove_unused_people.py.
CLEARED_ON_PURPOSE = {
    ("audit_logs", "user_id"),
    ("audit_logs", "student_id"),
    ("assignments", "assigned_by_user_id"),
    ("learning_activities", "created_by"),
    ("chapters", "created_by"),
    ("chapters", "updated_by"),
}
NOT_RECORDED = {
    "users": {
        "password_hash", "totp_secret", "totp_pending_secret", "totp_backup_codes_json", "totp_last_used_step", "photo_url",
    }
}


class Refused(Exception):
    """Something isn't as the plan says. Nothing is written."""


def _day(value):
    return value.date() if isinstance(value, datetime) else value


def _require(ok, message):
    if not ok:
        raise Refused(message)


def _pk(table):
    [column] = table.primary_key.columns
    return column


def find_roots(db, item) -> dict[str, set[str]] | None:
    """The plan's own rows, each checked against what the plan says of it.
    None when every one of them is already gone."""
    from app.models import (
        AcademicYear,
        Assignment,
        MockPaper,
        SchoolAdmin,
        Student,
        Teacher,
        TeacherSectionAssignment,
        User,
        WeeklyReportIssue,
        WeeklyReportNote,
    )

    sid, found, missing = item["school"], {}, []

    def take(model, key, label):
        row = db.get(model, key)
        if row is None:
            missing.append(f"{label} {key}")
            return None
        found.setdefault(model.__tablename__, set()).add(key)
        return row

    for key in item["practice"]:
        a = take(Assignment, key, "practice")
        if a is not None:
            _require(
                a.school_id == sid and a.class_name == "5" and a.section == "A" and _day(a.created_at) >= REHEARSAL_BEGAN,
                f"Practice {key} isn't class 5 A's, set in the rehearsal.",
            )
    for key, week, status in item["weekly_issues"]:
        i = take(WeeklyReportIssue, key, "weekly report")
        if i is not None:
            _require(
                i.school_id == sid and i.section == "A" and i.week_start == week and i.status == status
                and _day(i.issued_at) >= REHEARSAL_BEGAN,
                f"Weekly report {key} isn't the one in the plan.",
            )
    for student_id, level_id, section, week, begins in item["weekly_notes"]:
        n = db.query(WeeklyReportNote).filter_by(
            school_id=sid, class_level_id=level_id, section=section, week_start=week, student_id=student_id
        ).one_or_none()
        if n is None:
            missing.append(f"weekly note of {week}")
        else:
            _require(n.note.startswith(begins), "The weekly note isn't the rehearsal's.")
            found.setdefault("weekly_report_notes", set()).add(n.id)
    for key, label, current in item["years"]:
        y = take(AcademicYear, key, "school year")
        if y is not None:
            _require(
                y.school_id == sid and y.label == label and bool(y.is_current) == current,
                f"School year {key} isn't {label} as the plan has it.",
            )
    for key, code, section, day in item["class_rows"]:
        r = take(TeacherSectionAssignment, key, "class row")
        if r is not None:
            _require(
                r.school_id == sid and r.section == section and r.start_date == day and r.end_date == day
                and db.get(Teacher, r.teacher_id).teacher_code == code,
                f"Class row {key} isn't the rehearsal's.",
            )
    for role, model, column, people in (
        ("TEACHER", Teacher, "teacher_code", item["teachers"]),
        ("STUDENT", Student, "student_code", item["students"]),
    ):
        for key, code in people:
            u = take(User, key, "account")
            if u is not None:
                person = db.query(model).filter(model.user_id == key).one_or_none()
                _require(
                    u.role == role and person is not None and person.school_id == sid and getattr(person, column) == code,
                    f"Account {key} isn't {code}.",
                )
                _require(role != "STUDENT" or u.last_active_at is None, f"{code} has signed in, so it isn't a throwaway account.")
    for key in item["admins"]:
        u = take(User, key, "admin account")
        if u is not None:
            mine = db.query(SchoolAdmin).filter(SchoolAdmin.user_id == key).one_or_none()
            _require(
                u.role == "ADMIN" and mine is not None and mine.school_id == sid and not u.is_active,
                f"Admin account {key} isn't this school's deactivated admin.",
            )
            others = (
                db.query(User).join(SchoolAdmin, SchoolAdmin.user_id == User.id)
                .filter(SchoolAdmin.school_id == sid, User.is_active.is_(True), User.id != key).count()
            )
            _require(others > 0, "The school would be left with no active admin.")
    for key, title in item["papers"]:
        p = take(MockPaper, key, "mock paper")
        if p is not None:
            _require(p.school_id == sid and p.title == title and p.status == "WITHDRAWN", f"Mock paper {key} isn't the withdrawn one.")
    if not found:
        return None
    _require(not missing, "Only part of the plan is still there. Missing: " + "; ".join(missing))
    return found


def follow_links(db, roots):
    """Every row that goes with the roots, from the schema's foreign keys.
    Returns (rows by table, links cleared on rows that stay)."""
    from sqlalchemy import select

    from app.database import Base

    pointing = {}
    for table in Base.metadata.tables.values():
        for fk in table.foreign_keys:
            pointing.setdefault(fk.column.table.name, []).append((table, fk.parent, (fk.ondelete or "").upper()))

    gone = {name: set(ids) for name, ids in roots.items()}
    fresh = [(name, set(ids)) for name, ids in roots.items()]
    held = {}
    while fresh:
        name, ids = fresh.pop()
        for table, column, rule in pointing.get(name, []):
            rows = {r for (r,) in db.execute(select(_pk(table)).where(column.in_(ids)))}
            if not rows:
                continue
            if rule == "CASCADE":
                new = rows - gone.setdefault(table.name, set())
                if new:
                    gone[table.name] |= new
                    fresh.append((table.name, new))
            else:
                held.setdefault((table.name, column.name, rule), set()).update(rows)
    cleared, blocked = {}, []
    for (table, column, rule), rows in held.items():
        stay = rows - gone.get(table, set())
        if not stay:
            continue
        if rule == "SET NULL" or (table, column) in CLEARED_ON_PURPOSE:
            cleared[(table, column)] = stay
        else:
            blocked.append(f"{len(stay)} {table} row(s) through {column}")
    _require(not blocked, "Rows outside the plan still depend on it: " + "; ".join(blocked))
    return {k: v for k, v in gone.items() if v}, cleared


def check_live_rules(db, gone):
    """The links were followed by the models' ON DELETE rules. Production's
    come from the migrations: stop if one that matters here differs."""
    from sqlalchemy import text

    from app.database import Base

    if db.get_bind().dialect.name != "postgresql":
        return
    words = {"a": "", "r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}
    live = {
        (child, column): words[rule]
        for child, column, rule in db.execute(text(
            "SELECT c.conrelid::regclass::text, a.attname, c.confdeltype::text FROM pg_constraint c "
            "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] WHERE c.contype = 'f'"
        ))
    }
    wrong = []
    for table in Base.metadata.tables.values():
        for fk in table.foreign_keys:
            if fk.column.table.name in gone:
                model, real = (fk.ondelete or "").upper(), live.get((table.name, fk.parent.name))
                if real != model:
                    wrong.append(f"{table.name}.{fk.parent.name} is {real!r}, not {model!r}")
    _require(not wrong, "The database's own delete rules differ from the code's: " + "; ".join(sorted(wrong)))


def check_scope(db, item, gone):
    """Every row names this school, every child given the practice is its own,
    and the tables and counts are the plan's."""
    from sqlalchemy import select

    from app.database import Base
    from app.models import AssignmentTarget, Student

    for name, ids in gone.items():
        table = Base.metadata.tables[name]
        if "school_id" in table.c:
            schools = {s for (s,) in db.execute(select(table.c.school_id).where(_pk(table).in_(ids)).distinct())}
            _require(schools == {item["school"]}, f"A {name} row belongs to another school.")
    targets = gone.get("assignment_targets", set())
    if targets:
        schools = {
            s for (s,) in db.query(Student.school_id).join(AssignmentTarget, AssignmentTarget.student_id == Student.id)
            .filter(AssignmentTarget.id.in_(targets)).distinct()
        }
        _require(schools == {item["school"]}, "The practice was given to a child of another school.")
    for name in gone:
        _require(name in item["expect"], f"{len(gone[name])} {name} row(s) would go, and the plan has none.")
    for name, count in item["expect"].items():
        have = len(gone.get(name, set()))
        _require(count is None or have == count, f"The plan has {count} {name} row(s), and there are {have}.")


def survey(db):
    """The whole plan, read and checked. No writes."""
    from app.models import School
    from scripts.operator_guard import not_a_test_school_message

    parts, done = [], []
    for item in PLAN:
        school = db.get(School, item["school"])
        _require(school is not None and school.name == item["name"], f"{item['name']} isn't the school with that id.")
        refusal = not_a_test_school_message(school)
        _require(refusal is None, refusal)
        roots = find_roots(db, item)
        if roots is None:
            done.append(item["name"])
            continue
        gone, cleared = follow_links(db, roots)
        check_live_rules(db, gone)
        check_scope(db, item, gone)
        parts.append(SimpleNamespace(item=item, school=school, roots=roots, gone=gone, cleared=cleared))
    return parts, done


def code_for(parts) -> str:
    """Names the exact rows: how many go, and a digest of every id."""
    lines, total = [], 0
    for part in parts:
        for name, ids in sorted(part.gone.items()):
            total += len(ids)
            lines += [f"{name}:{i}" for i in sorted(ids)]
        for (table, column), ids in sorted(part.cleared.items()):
            # The log of a removed account grows by itself; it isn't what goes.
            if table != "audit_logs":
                lines += [f"{table}.{column}:{i}" for i in sorted(ids)]
    return f"{total}-{hashlib.sha256(chr(10).join(lines).encode()).hexdigest()[:8]}"


def report(parts):
    for part in parts:
        print(f"\n{part.item['name']}")
        for name, ids in sorted(part.gone.items()):
            print(f"  {len(ids):>5}  {name}")
        for (table, column), ids in sorted(part.cleared.items()):
            print(f"         (kept: {len(ids)} {table} row(s) lose their {column})")


def write_record(db, parts, path):
    from sqlalchemy import select

    from app.database import Base
    from app.models import AnswerAttachment
    from app.services import attachment_service

    record = {"takenAt": datetime.now(UTC).isoformat(), "schools": []}
    for part in parts:
        tables = {}
        for name, ids in sorted(part.gone.items()):
            if name == "user_sessions":
                continue
            table = Base.metadata.tables[name]
            columns = [c for c in table.c if c.name not in NOT_RECORDED.get(name, set())]
            tables[name] = [dict(r._mapping) for r in db.execute(select(*columns).where(_pk(table).in_(ids)))]
        pdfs = {}
        for key in part.gone.get("answer_attachments", set()):
            raw = attachment_service.read_bytes(db, db.get(AnswerAttachment, key))
            pdfs[key] = base64.b64encode(raw).decode() if raw else None
        record["schools"].append({"id": part.item["school"], "name": part.item["name"], "tables": tables, "pdfs": pdfs})
    path.write_text(json.dumps(record, indent=1, default=str), encoding="utf-8")


def _count_all(db):
    from sqlalchemy import func, select

    from app.database import Base

    return {t.name: db.execute(select(func.count()).select_from(t)).scalar() for t in Base.metadata.tables.values()}


def remove(db, parts, operator_id):
    """Everything in one transaction; the caller commits. Raises Refused if
    anything but the listed rows went."""
    from fastapi import HTTPException
    from sqlalchemy import delete, select, update

    from app.database import Base
    from app.models import AnswerAttachment, Assignment, Student, Teacher, User
    from app.services import mock_paper_service
    from app.services.audit_service import log_audit_event
    from scripts import remove_test_assignments, remove_unused_people

    before = _count_all(db)
    stored = sum(
        db.query(AnswerAttachment).filter(AnswerAttachment.id.in_(p.gone["answer_attachments"]),
                                          AnswerAttachment.storage_backend == "database").count()
        for p in parts if p.gone.get("answer_attachments")
    )
    for part in parts:
        item, school = part.item, part.school
        # Links from rows that stay go first, so no delete below meets one.
        for (name, column), ids in part.cleared.items():
            table = Base.metadata.tables[name]
            # A column that stamps the time of a change keeps its value: nobody
            # edited the row.
            same = {c.name: c for c in table.c if c.onupdate is not None}
            db.execute(update(table).where(_pk(table).in_(ids)).values({**same, column: None}))
        # The paths that already exist, for what they already do.
        if item["practice"]:
            rows = db.query(Assignment).filter(Assignment.id.in_(item["practice"])).all()
            remove_test_assignments.remove(db, school, "A", rows, class_name="5", operator_id=operator_id)
        if item["teachers"] or item["students"]:
            def people(model, listed):
                return db.query(model, User).join(User, User.id == model.user_id).filter(User.id.in_([k for k, _c in listed])).all()

            remove_unused_people.remove_people(
                db, school, people(Teacher, item["teachers"]), people(Student, item["students"]),
                operator_id=operator_id, even_if_used=True, only_listed=True,
            )
        for key, title in item["papers"]:
            try:
                summary = mock_paper_service.delete_paper(
                    db, SimpleNamespace(role="ADMIN", school_id=school.id), key, REASON, title
                )
            except HTTPException as exc:
                raise Refused(f"The mock paper couldn't be deleted ({exc.detail}).") from exc
            log_audit_event(db, "mock_paper.deleted", user_id=operator_id, details={**summary, "via": "remove_rehearsal_data.py"})
        db.flush()
        # The rest: the weekly reports, the note, the years, the class row and
        # the admin, children before parents.
        for table in reversed(Base.metadata.sorted_tables):
            if part.gone.get(table.name):
                db.execute(delete(table).where(_pk(table).in_(part.gone[table.name])))
        log_audit_event(
            db, "school.rehearsal_data_removed", user_id=operator_id,
            details={
                "schoolId": school.id, "school": school.name, "reason": REASON,
                "rows": {k: len(v) for k, v in sorted(part.gone.items())}, "via": "remove_rehearsal_data.py",
            },
        )
    db.flush()

    after = _count_all(db)
    wrong = []
    for name, was in before.items():
        going = sum(len(p.gone.get(name, set())) for p in parts) + (stored if name == "stored_files" else 0)
        if name == "audit_logs":
            if after[name] <= was:
                wrong.append("the activity log got shorter")
        elif was - after[name] != going:
            wrong.append(f"{name}: expected {going} to go, {was - after[name]} went")
    for part in parts:
        for name, ids in part.gone.items():
            table = Base.metadata.tables[name]
            if db.execute(select(_pk(table)).where(_pk(table).in_(ids)).limit(1)).first():
                wrong.append(f"a listed {name} row is still there")
    _require(not wrong, "ROLLED BACK. " + "; ".join(wrong))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--by", default=None, help="your Super Admin account's email (needed with --apply)")
    parser.add_argument("--code", default=None, help="the code the read-only run printed (needed with --apply)")
    parser.add_argument("--record", default=None, help="where to write the record; a file outside the repo")
    args = parser.parse_args()

    from sqlalchemy.exc import SQLAlchemyError

    from app.database import SessionLocal, engine
    from scripts.apply_answer_units import mask_database_url
    from scripts.operator_guard import not_a_super_admin_message, super_admin_by_email

    print(f"Target database: {mask_database_url(str(engine.url))}")
    if "sqlite" in str(engine.url):
        print("WARNING: DATABASE_URL is not set (or points at SQLite) -- this is not production.")
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    path = Path(args.record) if args.record else Path.home() / f"krama_rehearsal_record_{stamp}.json"
    path = path.expanduser().resolve()
    if REPO_ROOT in path.parents:
        print("The record holds children's answers, so it can't go inside the repo. Nothing written.")
        return 1

    db = SessionLocal()
    try:
        parts, done = survey(db)
        for name in done:
            print(f"\n{name}: already removed.")
        if not parts:
            print("\nNothing left to remove.")
            return 0
        report(parts)
        code = code_for(parts)
        if not args.apply:
            print(f"\nREAD ONLY: nothing was written. Code: {code}")
            print(f"To remove exactly these rows: --by you@example.com --code {code} --apply")
            return 0
        operator = super_admin_by_email(db, args.by)
        if operator is None:
            print(not_a_super_admin_message(args.by))
            return 1
        operator_id = operator.id
        if args.code != code:
            print(f"\nThe code is {code} now, not {args.code}. Read the list above again. Nothing written.")
            return 1
        # Nothing is held open while the question waits; it is all read again after.
        db.rollback()
        if input("\nRemove these rows for good? Type YES: ").strip() != "YES":
            print("Cancelled; nothing written.")
            return 0
        parts, _done = survey(db)
        _require(code_for(parts) == code, "Something changed while the question was open. Run it again. Nothing written.")
        write_record(db, parts, path)
        print(f"Record written: {path}")
        remove(db, parts, operator_id)
        db.commit()
        print(f"Done: {code.split('-')[0]} rows removed. Every other table was counted and is unchanged.")
        return 0
    except Refused as exc:
        db.rollback()
        print(f"\nSTOPPED, nothing written: {exc}")
        return 1
    except SQLAlchemyError as exc:
        db.rollback()
        first = str(getattr(exc, "orig", exc)).strip().splitlines()[0][:200]
        print(f"\nSTOPPED, nothing written: the database refused the change ({first}).")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
