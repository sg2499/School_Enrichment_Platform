"""schools: a test-school mark that the destructive scripts require (#251, A-017, A-018)

Revision ID: d6b3e9a2c471
Revises: c2e7a4b9f318
Create Date: 2026-11-30 19:45:00.000000

remove_unused_people.py and remove_test_assignments.py were allowed to empty a
school on an exact name match and a typed YES. A real pilot school in its first
week looks like a test school to both. They now refuse any school that is not
marked as a test school, and only scripts/mark_test_school.py sets the mark
(with an audit event naming the Super Admin).

Every existing row gets FALSE through the server default, so every school,
real or not, is treated as real until someone marks it: the safe reading of an
unknown. Nothing else is written. The mark changes nothing a school's own
people see.

Downgrade drops the column.
"""

import sqlalchemy as sa

from alembic import op

revision = "d6b3e9a2c471"
down_revision = "c2e7a4b9f318"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "schools",
        sa.Column("is_test", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("schools", "is_test")
