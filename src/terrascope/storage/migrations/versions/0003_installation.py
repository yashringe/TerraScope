"""Remember which storage directory belongs to this database."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the change."""
    op.create_table(
        "installation",
        sa.Column("singleton", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("storage_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint("singleton", name=op.f("ck_installation_single_row")),
        sa.PrimaryKeyConstraint("singleton", name=op.f("pk_installation")),
    )
