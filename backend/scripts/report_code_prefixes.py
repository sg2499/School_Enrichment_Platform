"""What the #274 migration will give each school as its code prefix.

READ-ONLY. This script never writes: it runs its SELECTs inside a read-only
transaction and rolls back.

    python scripts/report_code_prefixes.py

Run it from backend/ with DATABASE_URL set to the production database's
External connection string, BEFORE the #274 migration (a3d7c5e9f214) ships.

It works the prefixes out with the migration's own code (loaded from
alembic/versions/a3d7c5e9f214_add_school_code_prefix.py), over the schools as
they are, in the order the migration takes them. For each school it prints
the prefix it will get and the prefixes its existing codes carry, so a school
whose new codes would start differently from its old ones is visible before
anything changes. Existing codes are never rewritten.

It uses plain SQL on purpose: before the migration the schools table has no
code_prefix column, so the app's School model can't be read yet.

It prints school names, dates and code prefixes. No names of people, emails
or phone numbers.

Exit code: 0 when the column is not there yet (ready to migrate), 1 if the
migration has already run on this database.
"""

import importlib.util
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from sqlalchemy import inspect, text

from app.database import SessionLocal

MIGRATION = BACKEND / "alembic" / "versions" / "a3d7c5e9f214_add_school_code_prefix.py"


def load_migration():
    spec = importlib.util.spec_from_file_location("migration_a3d7c5e9f214", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def collect(db) -> dict:
    """The plan and the codes in use, as plain dicts. Split from main() for the tests."""
    migration = load_migration()
    already = "code_prefix" in {c["name"] for c in inspect(db.bind).get_columns("schools")}
    rows = db.execute(text("SELECT id, name, created_at FROM schools ORDER BY created_at, id")).fetchall()
    plan = migration.planned_prefixes([(r[0], r[1]) for r in rows])
    in_use: dict[str, dict[str, int]] = {}
    for table, column in (("students", "student_code"), ("teachers", "teacher_code")):
        for school_id, code in db.execute(text(f"SELECT school_id, {column} FROM {table}")).fetchall():
            parts = (code or "").upper().split("-")
            shape = parts[1] if len(parts) >= 3 and parts[0] in ("STU", "TCH") else f"other: {parts[0]}-"
            counts = in_use.setdefault(school_id, {})
            counts[shape] = counts.get(shape, 0) + 1
    return {
        "alreadyMigrated": already,
        "schools": [
            {
                "name": r[1],
                "created": r[2].date().isoformat() if r[2] else "unknown",
                "prefix": plan[r[0]],
                "codesCarry": in_use.get(r[0], {}),
            }
            for r in rows
        ],
    }


def main() -> int:
    db = SessionLocal()
    try:
        if db.bind.dialect.name == "postgresql":
            db.execute(text("SET TRANSACTION READ ONLY"))
        found = collect(db)
    finally:
        db.rollback()
        db.close()

    if found["alreadyMigrated"]:
        print("This database already has schools.code_prefix: the migration has run. Nothing to check.")
        return 1
    print(f"{len(found['schools'])} schools, in the order the migration takes them:\n")
    for s in found["schools"]:
        carry = ", ".join(f"{k} x{v}" for k, v in sorted(s["codesCarry"].items())) or "no codes yet"
        print(f"   {s['name']} (made {s['created']}): prefix {s['prefix']}   -- its codes now: {carry}")
    print("\nNew codes will begin STU-<prefix>- and TCH-<prefix>-. No existing code changes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
