"""Create runs, dataset versions and stored files."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the change."""
    op.create_table(
        "dataset",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("licence", sa.Text(), nullable=False),
        sa.Column("attribution", sa.Text(), nullable=False),
        sa.Column("documentation_url", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dataset")),
    )
    op.create_table(
        "raw_object",
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("sha256", name=op.f("pk_raw_object")),
    )
    op.create_table(
        "run",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("parameters", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("current_attempt", sa.Integer(), server_default="0", nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=True),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column(
            "output_version_id",
            sa.Uuid(),
            nullable=True,
            comment="Version this run produced, or an existing one with identical content",
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'waiting', 'succeeded', "
            "'insufficient_data', 'failed', 'cancelled')",
            name=op.f("ck_run_status"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_run")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_run_idempotency_key")),
    )
    op.create_index(op.f("ix_run_status_created_at"), "run", ["status", "created_at"], unique=False)
    op.create_table(
        "raw_retrieval",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_raw_retrieval_run_id_run")),
        sa.ForeignKeyConstraint(
            ["sha256"], ["raw_object.sha256"], name=op.f("fk_raw_retrieval_sha256_raw_object")
        ),
        sa.PrimaryKeyConstraint("run_id", "url", name=op.f("pk_raw_retrieval")),
    )
    op.create_index(op.f("ix_raw_retrieval_sha256"), "raw_retrieval", ["sha256"], unique=False)
    op.create_table(
        "run_attempt",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("worker", sa.Text(), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "outcome IN ('succeeded', 'failed', 'superseded')", name=op.f("ck_run_attempt_outcome")
        ),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_run_attempt_run_id_run")),
        sa.PrimaryKeyConstraint("run_id", "number", name=op.f("pk_run_attempt")),
    )
    op.create_table(
        "dataset_version",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("dataset_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=True),
        sa.Column("row_count", sa.BigInteger(), nullable=True),
        sa.Column("first_interval_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_interval_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("summary", postgresql.JSONB(), nullable=False),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(state = 'failed') = (failure_reason IS NOT NULL)",
            name=op.f("ck_dataset_version_failure_has_reason"),
        ),
        sa.CheckConstraint(
            "state <> 'ready' OR (content_hash IS NOT NULL AND row_count IS NOT NULL"
            " AND first_interval_start IS NOT NULL AND last_interval_end IS NOT NULL)",
            name=op.f("ck_dataset_version_ready_is_complete"),
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'validating', 'ready', 'failed')",
            name=op.f("ck_dataset_version_state"),
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"], ["dataset.id"], name=op.f("fk_dataset_version_dataset_id_dataset")
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "attempt"],
            ["run_attempt.run_id", "run_attempt.number"],
            name=op.f("fk_dataset_version_run_id_run_attempt"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dataset_version")),
    )
    op.create_index(
        op.f("ix_dataset_version_state_updated_at"),
        "dataset_version",
        ["state", "updated_at"],
        unique=False,
    )
    op.create_index(
        "uq_dataset_version_ready_content",
        "dataset_version",
        ["dataset_id", "content_hash"],
        unique=True,
        postgresql_where=sa.text("state = 'ready'"),
    )
    op.create_table(
        "stored_file",
        sa.Column("path", sa.Text(), nullable=False, comment="Relative to the storage directory"),
        sa.Column("version_id", sa.Uuid(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=True),
        sa.Column(
            "state_since",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(state = 'orphaned') = (version_id IS NULL)",
            name=op.f("ck_stored_file_orphan_has_no_version"),
        ),
        sa.CheckConstraint(
            "state IN ('present', 'missing', 'orphaned')", name=op.f("ck_stored_file_state")
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["dataset_version.id"],
            name=op.f("fk_stored_file_version_id_dataset_version"),
        ),
        sa.PrimaryKeyConstraint("path", name=op.f("pk_stored_file")),
    )
    op.create_index(op.f("ix_stored_file_version_id"), "stored_file", ["version_id"], unique=False)
    # run and dataset_version refer to each other, so one key has to be added afterwards.
    op.create_foreign_key(
        op.f("fk_run_output_version_id_dataset_version"),
        "run",
        "dataset_version",
        ["output_version_id"],
        ["id"],
    )
