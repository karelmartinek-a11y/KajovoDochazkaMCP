"""Serialize monthly selection changes and distinguish empty from unconfigured."""

import sqlalchemy as sa

from alembic import op

revision = "2026_12_31_0037"
down_revision = "2026_12_26_0036"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "shift_plan_selections",
        sa.Column("year", sa.Integer, primary_key=True),
        sa.Column("month", sa.Integer, primary_key=True),
        sa.Column("empty", sa.Boolean, nullable=False),
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT 1 FROM shift_plan_selections WHERE empty LIMIT 1")):
        raise RuntimeError("Explicit empty shift selections must be preserved")
    op.drop_table("shift_plan_selections")
