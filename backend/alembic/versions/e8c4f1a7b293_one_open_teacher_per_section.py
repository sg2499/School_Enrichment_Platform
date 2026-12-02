"""teacher_section_assignments: one open row per section and subject (#275)

Revision ID: e8c4f1a7b293
Revises: d6b3e9a2c471
Create Date: 2026-12-02 12:30:00.000000

A partial unique index on (school_id, class_level_id, section, board_course_id)
where end_date IS NULL: one teacher of record at a time for a section and
subject. Until now only the service's own look-up stood in the way of a second
open row, and nothing stopped two requests passing it together.

The index is on the section exactly as stored, matching every look-up.

Writes no rows. If production already held two open rows for one section and
subject, creating the index would fail and the deploy would stop with the old
code still serving; backend/scripts/report_teacher_assignment_state.py is run
on production before this ships to prove it does not.

Downgrade drops the index.
"""

import sqlalchemy as sa

from alembic import op

revision = "e8c4f1a7b293"
down_revision = "d6b3e9a2c471"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_tsa_one_open_per_section",
        "teacher_section_assignments",
        ["school_id", "class_level_id", "section", "board_course_id"],
        unique=True,
        postgresql_where=sa.text("end_date IS NULL"),
        sqlite_where=sa.text("end_date IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_tsa_one_open_per_section", table_name="teacher_section_assignments")
