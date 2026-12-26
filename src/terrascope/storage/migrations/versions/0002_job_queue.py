"""Connect runs to queue jobs, and add cancellation.

The queue's own tables come from the migrations that Procrastinate ships.
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = "procrastinate_0043"


def upgrade() -> None:
    """Apply the change."""
    op.add_column(
        "run",
        sa.Column("job_id", sa.BigInteger(), comment="Queue job that may execute this run now"),
    )
    op.add_column("run", sa.Column("cancel_requested_at", sa.DateTime(timezone=True)))
    op.drop_constraint(op.f("ck_run_attempt_outcome"), "run_attempt")
    op.create_check_constraint(
        op.f("ck_run_attempt_outcome"),
        "run_attempt",
        "outcome IN ('succeeded', 'failed', 'superseded', 'lost', 'interrupted', 'cancelled')",
    )
