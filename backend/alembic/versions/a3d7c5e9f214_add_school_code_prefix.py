"""schools.code_prefix: each school's own prefix for sign-in codes (#274)

Revision ID: a3d7c5e9f214
Revises: e8c4f1a7b293
Create Date: 2026-12-04 13:30:00.000000

Until now a code's prefix was the first four letters of the school's name,
worked out each time, so "Krama Demo School" and "Krama ICSE" both issued
KRAM codes. This adds a stored prefix, unique on Krama, and fills it in for
every school already there.

The fill works on any database, not from a list of names. Schools are taken
in the order they were made (then by id), and each gets the first free
candidate from the copy of `candidate_prefixes` below: first the name's first
four letters, which is the prefix its codes already carry, so the older of two
schools that derived the same prefix keeps it; for the newer one, the first
letter followed by the other words' letters ("Krama ICSE" gives KICS); then
five and six letters; then the first four letters with one or two letters
added. Every candidate is 2 to 6 capital letters and never STU or TCH.

backend/scripts/report_code_prefixes.py prints, read-only, what this will give
each school; it is run on production before this ships. On production (4 Dec
2026) that is ABC Public School ABCP, Krama Demo School KRAM, Krama ICSE
KICS, MathPath MATH.

No code is rewritten: STU-KRAM-... codes at Krama ICSE keep working.

The candidate function is copied here, frozen, rather than imported from
app/services/code_prefix.py: a migration must give the same answer however
the app's code changes later. tests/test_code_prefix_274.py checks the two
agree today.

Downgrade drops the index and the column.
"""

import re
import string

import sqlalchemy as sa

from alembic import op

revision = "a3d7c5e9f214"
down_revision = "e8c4f1a7b293"
branch_labels = None
depends_on = None

_PREFIX = re.compile(r"^[A-Z]{2,6}$")
_RESERVED = ("STU", "TCH")


def _letters(text):
    return re.sub(r"[^A-Za-z]", "", text or "").upper()


def candidate_prefixes(school_name):
    letters = _letters(school_name)
    words = [w for w in (_letters(part) for part in (school_name or "").split()) if w]
    base = letters[:4] or "SCH"
    raw = [base]
    if len(words) > 1:
        raw.append((words[0][0] + "".join(words[1:]))[:4])
    raw += [letters[:5], letters[:6]]
    raw += [base + a for a in string.ascii_uppercase]
    raw += [base + a + b for a in string.ascii_uppercase for b in string.ascii_uppercase]
    seen = set()
    for candidate in raw:
        if candidate in seen or not _PREFIX.match(candidate) or candidate in _RESERVED:
            continue
        seen.add(candidate)
        yield candidate


def planned_prefixes(rows):
    """[(id, name)] in the order the schools were made -> {id: prefix}."""
    taken = set()
    out = {}
    for school_id, name in rows:
        prefix = next(c for c in candidate_prefixes(name) if c not in taken)
        taken.add(prefix)
        out[school_id] = prefix
    return out


def upgrade() -> None:
    op.add_column("schools", sa.Column("code_prefix", sa.String(length=6), nullable=True))
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, name FROM schools ORDER BY created_at, id")).fetchall()
    for school_id, prefix in planned_prefixes([(r[0], r[1]) for r in rows]).items():
        bind.execute(
            sa.text("UPDATE schools SET code_prefix = :prefix WHERE id = :id"), {"prefix": prefix, "id": school_id}
        )
    op.create_index("uq_schools_code_prefix", "schools", ["code_prefix"], unique=True)


def downgrade() -> None:
    op.drop_index("uq_schools_code_prefix", table_name="schools")
    op.drop_column("schools", "code_prefix")
