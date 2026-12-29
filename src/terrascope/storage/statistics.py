"""Numbers about the condition of the system, for monitoring."""

from dataclasses import dataclass
from datetime import timedelta

import sqlalchemy as sa

from terrascope.domain.lifecycle import FileState, RunStatus, VersionState
from terrascope.storage import conversations
from terrascope.storage.schema import (
    assistant_session,
    dataset_version,
    model_call,
    provider_call,
    raw_object,
    run,
    run_attempt,
    stored_file,
)

DURATION_BUCKETS = (1.0, 5.0, 15.0, 60.0, 300.0, 900.0)
CALL_BUCKETS = (0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)
BUDGET_SPANS = (60, 3600, 86_400)

_jobs = sa.table(
    "procrastinate_jobs",
    sa.column("queue_name"),
    sa.column("status", sa.Text),
    sa.column("scheduled_at", sa.DateTime(timezone=True)),
    sa.column("id"),
)
_workers = sa.table(
    "procrastinate_workers", sa.column("last_heartbeat", sa.DateTime(timezone=True))
)
_OUTCOME = sa.func.coalesce(provider_call.c.outcome, "unknown")
_ALIVE = sa.text("last_heartbeat > now() - interval '30 seconds'")


@dataclass(frozen=True, slots=True)
class Durations:
    """How long the attempts of one kind took. Buckets are cumulative."""

    buckets: tuple[int, ...]
    count: int
    total_seconds: float


@dataclass(frozen=True, slots=True)
class Statistics:
    """One reading. It comes from the database, so it includes the work of every process."""

    unfinished_runs: dict[tuple[str, str], int]
    """By kind and status."""

    oldest_wait_seconds: float
    """How long the oldest run that could start now has been waiting."""

    failed_runs: dict[tuple[str, str], int]
    """By kind and reason, which is the name of an exception or ``attempts_exhausted``."""

    durations: dict[str, Durations]
    damaged_files: dict[str, int]
    workers: int
    provider_calls: dict[tuple[str, str], int]
    """By host and outcome."""

    provider_durations: dict[str, Durations]
    provider_bytes: dict[str, int]
    provider_costs: dict[tuple[str, int], float]
    """Used of the limits, by host and span in seconds."""

    stored_rows: dict[str, int]
    """By dataset, in ready versions."""

    storage_bytes: dict[str, int]
    """By area of the storage directory."""

    model_calls: dict[tuple[str, str, bool], tuple[int, int, int]]
    """Calls, input tokens and output tokens by model, purpose and whether the reply was usable."""

    model_tokens_today: int
    conversations: dict[str, int]
    """By status."""


def count_unfinished(connection: sa.Connection) -> dict[tuple[str, str], int]:
    """Count the runs that still have work to do, by kind and status."""
    rows = connection.execute(
        sa.select(run.c.kind, run.c.status, sa.func.count())
        .where(run.c.status.in_((RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.WAITING)))
        .group_by(run.c.kind, run.c.status)
    )
    return {(kind, status): count for kind, status, count in rows}


def count_workers(connection: sa.Connection) -> int:
    """Count the workers that reported within the last 30 seconds."""
    return connection.execute(
        sa.select(sa.func.count()).select_from(_workers).where(_ALIVE)
    ).scalar_one()


def read_statistics(engine: sa.Engine) -> Statistics:
    """Take a reading."""
    seconds = sa.extract("epoch", run_attempt.c.ended_at - run_attempt.c.started_at)
    due = sa.func.coalesce(_jobs.c.scheduled_at, run.c.created_at)
    reason = sa.func.split_part(run.c.error, ":", 1)
    with engine.connect() as connection:
        unfinished = count_unfinished(connection)
        oldest = connection.execute(
            sa.select(sa.extract("epoch", sa.func.now() - sa.func.min(due)))
            .select_from(run)
            .join(_jobs, _jobs.c.id == run.c.job_id)
            .where(run.c.status == RunStatus.QUEUED, due <= sa.func.now())
        ).scalar_one()
        failed = connection.execute(
            sa.select(run.c.kind, reason, sa.func.count())
            .where(run.c.status == RunStatus.FAILED)
            .group_by(run.c.kind, reason)
        ).all()
        durations = connection.execute(
            sa.select(
                run.c.kind,
                sa.func.count(),
                sa.func.sum(seconds),
                *(sa.func.count().filter(seconds <= bound) for bound in DURATION_BUCKETS),
            )
            .join(run_attempt, run_attempt.c.run_id == run.c.id)
            .where(run_attempt.c.ended_at.is_not(None))
            .group_by(run.c.kind)
        ).all()
        damaged = connection.execute(
            sa.select(stored_file.c.state, sa.func.count())
            .where(stored_file.c.state != FileState.PRESENT)
            .group_by(stored_file.c.state)
        ).all()
        workers = count_workers(connection)
        calls = connection.execute(
            sa.select(provider_call.c.host, _OUTCOME, sa.func.count()).group_by(
                provider_call.c.host, _OUTCOME
            )
        ).all()
        hosts = connection.execute(
            sa.select(
                provider_call.c.host,
                sa.func.coalesce(sa.func.sum(provider_call.c.size_bytes), 0),
                sa.func.count(provider_call.c.seconds),
                sa.func.coalesce(sa.func.sum(provider_call.c.seconds), 0.0),
                *(
                    sa.func.count().filter(provider_call.c.seconds <= bound)
                    for bound in CALL_BUCKETS
                ),
            ).group_by(provider_call.c.host)
        ).all()
        costs = {
            (host, span): cost
            for span in BUDGET_SPANS
            for host, cost in connection.execute(
                sa.select(
                    provider_call.c.host,
                    sa.func.coalesce(
                        sa.func.sum(provider_call.c.cost).filter(
                            provider_call.c.called_at
                            > sa.func.now() - sa.func.make_interval(0, 0, 0, 0, 0, 0, span)
                        ),
                        0.0,
                    ),
                ).group_by(provider_call.c.host)
            )
        }
        rows = connection.execute(
            sa.select(dataset_version.c.dataset_id, sa.func.sum(dataset_version.c.row_count))
            .where(dataset_version.c.state == VersionState.READY)
            .group_by(dataset_version.c.dataset_id)
        ).all()
        models = connection.execute(
            sa.select(
                model_call.c.model,
                model_call.c.purpose,
                model_call.c.usable,
                sa.func.count(),
                sa.func.sum(model_call.c.input_tokens),
                sa.func.sum(model_call.c.output_tokens),
            ).group_by(model_call.c.model, model_call.c.purpose, model_call.c.usable)
        ).all()
        tokens_today = conversations.count_tokens(connection, span=timedelta(days=1))
        sessions = connection.execute(
            sa.select(assistant_session.c.status, sa.func.count()).group_by(
                assistant_session.c.status
            )
        ).all()
        raw_bytes = connection.execute(sa.select(sa.func.sum(raw_object.c.size_bytes))).scalar()
        curated_bytes = connection.execute(
            sa.select(sa.func.sum(stored_file.c.size_bytes)).where(
                stored_file.c.state != FileState.MISSING
            )
        ).scalar()
    return Statistics(
        unfinished_runs=unfinished,
        oldest_wait_seconds=float(oldest or 0.0),
        failed_runs={(kind, why): count for kind, why, count in failed},
        durations={
            kind: Durations(tuple(buckets), count, float(total))
            for kind, count, total, *buckets in durations
        },
        damaged_files={str(state): 0 for state in (FileState.MISSING, FileState.ORPHANED)}
        | dict(damaged),
        workers=workers,
        provider_calls={(host, outcome): count for host, outcome, count in calls},
        provider_durations={
            host: Durations(tuple(buckets), count, total)
            for host, _, count, total, *buckets in hosts
        },
        provider_bytes={host: int(size) for host, size, *_ in hosts},
        provider_costs=costs,
        stored_rows={dataset_id: int(count) for dataset_id, count in rows},
        storage_bytes={"raw": int(raw_bytes or 0), "curated": int(curated_bytes or 0)},
        model_calls={
            (model, purpose, usable): (count, int(received), int(written))
            for model, purpose, usable, count, received, written in models
        },
        model_tokens_today=tokens_today,
        conversations={str(status): int(count) for status, count in sessions},
    )
