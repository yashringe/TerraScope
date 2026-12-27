"""Runs that repeat another run."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the change."""
    op.add_column(
        "run",
        sa.Column("parent_id", sa.Uuid(), nullable=True, comment="Run that this one repeats"),
    )
    op.create_foreign_key(op.f("fk_run_parent_id_run"), "run", "run", ["parent_id"], ["id"])
