"""Append-only attendance email preferences and message revisions."""
import sqlalchemy as sa

from alembic import op

revision = "2026_12_26_0036"
down_revision = "2026_11_24_0035"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "attendance_email_revision",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("revision", sa.Integer, primary_key=True),
        sa.Column("native_id", sa.Integer),
        sa.Column("value", sa.JSON, nullable=False),
        sa.Column("actor", sa.String(48), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_attendance_email_native", "attendance_email_revision", ["native_id"])


def downgrade():
    raise RuntimeError("Attendance email history must be preserved")
