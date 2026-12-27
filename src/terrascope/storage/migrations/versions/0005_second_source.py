"""A record of all downloads, and the variables of each dataset."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the change."""
    op.create_table(
        "provider_call",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("host", sa.Text(), nullable=False),
        sa.Column("called_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cost", sa.Float(), nullable=False),
        sa.Column(
            "outcome",
            sa.Text(),
            comment="Null while it runs, or if its worker died",
            nullable=True,
        ),
        sa.Column("seconds", sa.Float(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_provider_call")),
    )
    op.create_index(op.f("ix_provider_call_host_called_at"), "provider_call", ["host", "called_at"])
    op.add_column(
        "dataset",
        sa.Column("variables", ARRAY(sa.Text()), server_default="{}", nullable=False),
    )
    op.execute(
        "UPDATE dataset SET variables = '{air_temperature_mean,precipitation_sum}'"
        " WHERE id = 'dwd-daily-kl'"
    )
    op.create_index(op.f("ix_raw_retrieval_url"), "raw_retrieval", ["url"])
