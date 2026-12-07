"""sign_in_failures: wrong passwords counted per account and address (R3-1)

Revision ID: b6e2d9f4a1c7
Revises: a3d7c5e9f214
Create Date: 2026-12-07 14:00:00.000000

Five wrong passwords used to lock an account everywhere, so anyone who knew
a teacher's code could keep that teacher out by guessing on purpose. Each
address now has its own count (app/models/models.py SignInFailure). Nothing
is copied in: a count in progress on users.failed_login_attempts stays where
it is and now only counts wrong two-factor codes; a lock already running on
users.locked_until runs out as before.

Downgrade drops the table.
"""

import sqlalchemy as sa

from alembic import op

revision = "b6e2d9f4a1c7"
down_revision = "a3d7c5e9f214"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "sign_in_failures",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("address_key", sa.String(length=64), nullable=False),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "address_key", name="uq_sign_in_failures_user_address"),
    )
    op.create_index("ix_sign_in_failures_user_id", "sign_in_failures", ["user_id"])


def downgrade():
    op.drop_index("ix_sign_in_failures_user_id", table_name="sign_in_failures")
    op.drop_table("sign_in_failures")
