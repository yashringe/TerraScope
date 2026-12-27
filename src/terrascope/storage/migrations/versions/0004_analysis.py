"""Results of analyses, their input versions, and the software that did the work."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the change."""
    op.create_table(
        "software",
        sa.Column("hash", sa.Text(), nullable=False),
        sa.Column("details", JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("hash", name=op.f("pk_software")),
    )
    op.create_table(
        "run_input",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_run_input_run_id_run")),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["dataset_version.id"],
            name=op.f("fk_run_input_version_id_dataset_version"),
        ),
        sa.PrimaryKeyConstraint("run_id", "role", name=op.f("pk_run_input")),
    )
    op.create_index(op.f("ix_run_input_version_id"), "run_input", ["version_id"])
    op.add_column("run", sa.Column("result", JSONB(), nullable=True))
    # Attempts from before this migration keep NULL, because nobody recorded their software.
    op.add_column("run_attempt", sa.Column("software_hash", sa.Text(), nullable=True))
    op.create_foreign_key(
        op.f("fk_run_attempt_software_hash_software"),
        "run_attempt",
        "software",
        ["software_hash"],
        ["hash"],
    )
