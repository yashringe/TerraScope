"""Numbers about the condition of the system, for monitoring."""

from dataclasses import dataclass

import sqlalchemy as sa

from terrascope.domain.lifecycle import FileState, RunStatus
from terrascope.storage.schema import run, run_attempt, stored_file

DURATION_BUCKETS = (1.0, 5.0, 15.0, 60.0, 300.0, 900.0)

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


def read_statistics(engine: sa.Engine) -> Statistics:
    """Take a reading."""
    seconds = sa.extract("epoch", run_attempt.c.ended_at - run_attempt.c.started_at)
    due = sa.func.coalesce(_jobs.c.scheduled_at, run.c.created_at)
    reason = sa.func.split_part(run.c.error, ":", 1)
    with engine.connect() as connection:
        unfinished = connection.execute(
            sa.select(run.c.kind, run.c.status, sa.func.count())
            .where(run.c.status.in_((RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.WAITING)))
            .group_by(run.c.kind, run.c.status)
        ).all()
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
        workers = connection.execute(
            sa.select(sa.func.count()).select_from(_workers).where(_ALIVE)
        ).scalar_one()
    return Statistics(
        unfinished_runs={(kind, status): count for kind, status, count in unfinished},
        oldest_wait_seconds=float(oldest or 0.0),
        failed_runs={(kind, why): count for kind, why, count in failed},
        durations={
            kind: Durations(tuple(buckets), count, float(total))
            for kind, count, total, *buckets in durations
        },
        damaged_files={str(state): 0 for state in (FileState.MISSING, FileState.ORPHANED)}
        | dict(damaged),
        workers=workers,
    )
