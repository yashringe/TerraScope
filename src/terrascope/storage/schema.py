"""Database tables. Migrations create them; a test checks that the two agree."""

from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from terrascope.domain.lifecycle import AttemptOutcome, FileState, RunStatus, VersionState

metadata = sa.MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    }
)


def _one_of(column: str, values: Iterable[str]) -> sa.CheckConstraint:
    allowed = ", ".join(f"'{value}'" for value in values)
    return sa.CheckConstraint(f"{column} IN ({allowed})", name=column)


def _timestamp(name: str, *, nullable: bool = False, default: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if default else None,
    )


installation = sa.Table(
    "installation",
    metadata,
    sa.Column("singleton", sa.Boolean, primary_key=True, server_default=sa.true()),
    sa.Column("storage_id", sa.Uuid, nullable=False),
    sa.CheckConstraint("singleton", name="single_row"),
)

dataset = sa.Table(
    "dataset",
    metadata,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("provider", sa.Text, nullable=False),
    sa.Column("origin", sa.Text, nullable=False),
    sa.Column("licence", sa.Text, nullable=False),
    sa.Column("attribution", sa.Text, nullable=False),
    sa.Column("documentation_url", sa.Text, nullable=False),
    sa.Column("variables", ARRAY(sa.Text), nullable=False, server_default="{}"),
)

software = sa.Table(
    "software",
    metadata,
    sa.Column("hash", sa.Text, primary_key=True),
    sa.Column("details", JSONB, nullable=False),
)

run = sa.Table(
    "run",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("parameters", JSONB, nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("current_attempt", sa.Integer, nullable=False, server_default="0"),
    sa.Column("idempotency_key", sa.Text, unique=True),
    sa.Column("code_version", sa.Text, nullable=False),
    sa.Column(
        "output_version_id",
        sa.Uuid,
        sa.ForeignKey("dataset_version.id", use_alter=True),
        comment="Version this run produced, or an existing one with identical content",
    ),
    sa.Column("result", JSONB(none_as_null=True)),
    sa.Column("error", sa.Text),
    sa.Column("parent_id", sa.ForeignKey("run.id"), comment="Run that this one repeats"),
    sa.Column("job_id", sa.BigInteger, comment="Queue job that may execute this run now"),
    _timestamp("cancel_requested_at", nullable=True),
    _timestamp("created_at", default=True),
    _timestamp("finished_at", nullable=True),
    _one_of("status", RunStatus),
    sa.Index(None, "status", "created_at"),
)

run_attempt = sa.Table(
    "run_attempt",
    metadata,
    sa.Column("run_id", sa.ForeignKey("run.id"), primary_key=True),
    sa.Column("number", sa.Integer, primary_key=True, autoincrement=False),
    sa.Column("worker", sa.Text, nullable=False),
    _timestamp("started_at", default=True),
    _timestamp("ended_at", nullable=True),
    sa.Column("outcome", sa.Text),
    sa.Column("error", sa.Text),
    sa.Column("software_hash", sa.ForeignKey("software.hash")),
    _one_of("outcome", AttemptOutcome),
)

dataset_version = sa.Table(
    "dataset_version",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("dataset_id", sa.ForeignKey("dataset.id"), nullable=False),
    sa.Column("run_id", sa.Uuid, nullable=False),
    sa.Column("attempt", sa.Integer, nullable=False),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("schema_version", sa.Text, nullable=False),
    sa.Column("content_hash", sa.Text),
    sa.Column("row_count", sa.BigInteger),
    _timestamp("first_interval_start", nullable=True),
    _timestamp("last_interval_end", nullable=True),
    sa.Column("summary", JSONB, nullable=False),
    sa.Column("failure_reason", sa.Text),
    _timestamp("created_at", default=True),
    _timestamp("updated_at", default=True),
    sa.ForeignKeyConstraint(["run_id", "attempt"], ["run_attempt.run_id", "run_attempt.number"]),
    _one_of("state", VersionState),
    sa.CheckConstraint(
        "state <> 'ready' OR (content_hash IS NOT NULL AND row_count IS NOT NULL"
        " AND first_interval_start IS NOT NULL AND last_interval_end IS NOT NULL)",
        name="ready_is_complete",
    ),
    sa.CheckConstraint(
        "(state = 'failed') = (failure_reason IS NOT NULL)", name="failure_has_reason"
    ),
    sa.Index(
        "uq_dataset_version_ready_content",
        "dataset_id",
        "content_hash",
        unique=True,
        postgresql_where=sa.text("state = 'ready'"),
    ),
    sa.Index(None, "state", "updated_at"),
)

run_input = sa.Table(
    "run_input",
    metadata,
    sa.Column("run_id", sa.ForeignKey("run.id"), primary_key=True),
    sa.Column("role", sa.Text, primary_key=True),
    sa.Column("version_id", sa.ForeignKey("dataset_version.id"), nullable=False, index=True),
)

stored_file = sa.Table(
    "stored_file",
    metadata,
    sa.Column("path", sa.Text, primary_key=True, comment="Relative to the storage directory"),
    sa.Column("version_id", sa.ForeignKey("dataset_version.id"), index=True),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("size_bytes", sa.BigInteger, nullable=False),
    sa.Column("sha256", sa.Text),
    _timestamp("state_since", default=True),
    _one_of("state", FileState),
    sa.CheckConstraint("(state = 'orphaned') = (version_id IS NULL)", name="orphan_has_no_version"),
)

raw_object = sa.Table(
    "raw_object",
    metadata,
    sa.Column("sha256", sa.Text, primary_key=True),
    sa.Column("size_bytes", sa.BigInteger, nullable=False),
    _timestamp("created_at", default=True),
)

raw_retrieval = sa.Table(
    "raw_retrieval",
    metadata,
    sa.Column("run_id", sa.ForeignKey("run.id"), primary_key=True),
    sa.Column("url", sa.Text, primary_key=True, index=True),
    sa.Column("role", sa.Text, nullable=False),
    sa.Column("sha256", sa.ForeignKey("raw_object.sha256"), nullable=False, index=True),
    _timestamp("retrieved_at"),
)

provider_call = sa.Table(
    "provider_call",
    metadata,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("host", sa.Text, nullable=False),
    _timestamp("called_at"),
    sa.Column("cost", sa.Float, nullable=False),
    sa.Column("outcome", sa.Text, comment="Null while it runs, or if its worker died"),
    sa.Column("seconds", sa.Float),
    sa.Column("size_bytes", sa.BigInteger),
    sa.Index(None, "host", "called_at"),
)

assistant_session = sa.Table(
    "assistant_session",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("state", JSONB, nullable=False),
    _timestamp("created_at", default=True),
    _timestamp("updated_at", default=True),
)

assistant_turn = sa.Table(
    "assistant_turn",
    metadata,
    sa.Column("session_id", sa.ForeignKey("assistant_session.id"), primary_key=True),
    sa.Column("number", sa.Integer, primary_key=True, autoincrement=False),
    sa.Column("run_id", sa.ForeignKey("run.id"), nullable=False),
    sa.Column("question", sa.Text, nullable=False),
    sa.Column("reader", sa.Text, comment="Model and prompt, or the rules"),
    sa.Column("proposal", JSONB(none_as_null=True), comment="What the reader understood"),
    sa.Column("steps", JSONB(none_as_null=True), comment="The checked plan with its runs"),
    sa.Column("status", sa.Text),
    sa.Column("reply", sa.Text),
)

model_call = sa.Table(
    "model_call",
    metadata,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("session_id", sa.ForeignKey("assistant_session.id"), nullable=False, index=True),
    sa.Column("model", sa.Text, nullable=False),
    sa.Column("purpose", sa.Text, nullable=False),
    sa.Column("usable", sa.Boolean, nullable=False),
    sa.Column("input_tokens", sa.Integer, nullable=False),
    sa.Column("output_tokens", sa.Integer, nullable=False),
    _timestamp("called_at", default=True),
    sa.Index(None, "called_at"),
)
