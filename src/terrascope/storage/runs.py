"""Runs and their attempts.

Every function takes an open connection, so the caller decides what is committed together.
"""

from dataclasses import dataclass
from importlib.metadata import version
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from terrascope.domain.errors import (
    QueueFullError,
    RunCancelledError,
    RunConflictError,
    StaleAttemptError,
)
from terrascope.domain.lifecycle import FINAL_RUN_STATUSES, AttemptOutcome, RunStatus
from terrascope.storage.schema import run, run_attempt

MAX_UNFINISHED_RUNS = 200


@dataclass(frozen=True, slots=True)
class Attempt:
    """One execution of a run. The number proves ownership when results are committed."""

    run_id: UUID
    number: int


def create_run(
    connection: sa.Connection,
    kind: str,
    parameters: dict[str, Any],
    idempotency_key: str | None = None,
) -> tuple[UUID, bool]:
    """Record a run, or find the existing run with the same idempotency key.

    Returns:
        The ID, and whether the run is new.

    Raises:
        RunConflictError: If the key was already used for a different request.
    """
    created: UUID | None = connection.execute(
        insert(run)
        .values(
            id=uuid4(),
            kind=kind,
            parameters=parameters,
            status=RunStatus.QUEUED,
            idempotency_key=idempotency_key,
            code_version=version("terrascope"),
        )
        .on_conflict_do_nothing(index_elements=[run.c.idempotency_key])
        .returning(run.c.id)
    ).scalar_one_or_none()
    if created is not None:
        return created, True

    existing = connection.execute(
        sa.select(run.c.id, run.c.kind, run.c.parameters).where(
            run.c.idempotency_key == idempotency_key
        )
    ).one()
    if (existing.kind, existing.parameters) != (kind, parameters):
        raise RunConflictError(f"idempotency key {idempotency_key!r} belongs to another request")
    return existing.id, False


def require_capacity(connection: sa.Connection) -> None:
    """Refuse a new run while too many are unfinished, so that a mistake cannot flood the queue.

    Raises:
        QueueFullError: If ``MAX_UNFINISHED_RUNS`` is exceeded. The new run counts already.
    """
    unfinished = connection.execute(
        sa.select(sa.func.count())
        .select_from(run)
        .where(run.c.status.not_in(tuple(FINAL_RUN_STATUSES)))
    ).scalar_one()
    if unfinished > MAX_UNFINISHED_RUNS:
        raise QueueFullError(f"{MAX_UNFINISHED_RUNS} runs are already unfinished")


def start_attempt(
    connection: sa.Connection, run_id: UUID, worker: str, job_id: int | None = None
) -> Attempt:
    """Take over a run. An attempt that is still open loses its right to commit.

    Raises:
        RunConflictError: If the run does not exist, has ended or belongs to another job.
    """
    row = connection.execute(
        sa.select(run.c.status, run.c.current_attempt, run.c.job_id)
        .where(run.c.id == run_id)
        .with_for_update()
    ).one_or_none()
    if row is None:
        raise RunConflictError(f"run {run_id} does not exist")
    if row.status in FINAL_RUN_STATUSES:
        raise RunConflictError(f"run {run_id} has already ended as {row.status}")
    if job_id is not None and row.job_id != job_id:
        raise RunConflictError(f"run {run_id} now belongs to job {row.job_id}, not {job_id}")

    connection.execute(
        sa.update(run_attempt)
        .where(run_attempt.c.run_id == run_id, run_attempt.c.ended_at.is_(None))
        .values(ended_at=sa.func.now(), outcome=AttemptOutcome.SUPERSEDED)
    )
    attempt = Attempt(run_id, row.current_attempt + 1)
    connection.execute(
        sa.insert(run_attempt).values(run_id=run_id, number=attempt.number, worker=worker)
    )
    connection.execute(
        sa.update(run)
        .where(run.c.id == run_id)
        .values(status=RunStatus.RUNNING, current_attempt=attempt.number)
    )
    return attempt


def lock_current(connection: sa.Connection, attempt: Attempt) -> bool:
    """Lock the run until the transaction ends, and check that the attempt still owns it.

    Returns:
        Whether someone has asked to cancel the run.

    Raises:
        StaleAttemptError: If another attempt has taken over or the run has ended.
    """
    row = connection.execute(
        sa.select(run.c.status, run.c.current_attempt, run.c.cancel_requested_at)
        .where(run.c.id == attempt.run_id)
        .with_for_update()
    ).one()
    if row.status != RunStatus.RUNNING or row.current_attempt != attempt.number:
        raise StaleAttemptError(
            f"attempt {attempt.number} no longer owns run {attempt.run_id}"
            f" (now {row.status}, attempt {row.current_attempt})"
        )
    return row.cancel_requested_at is not None


def require_current(connection: sa.Connection, attempt: Attempt) -> None:
    """Check that the attempt may continue. Holds the same lock as ``lock_current``.

    Raises:
        StaleAttemptError: If another attempt has taken over or the run has ended.
        RunCancelledError: If someone has asked to cancel the run.
    """
    if lock_current(connection, attempt):
        raise RunCancelledError(f"run {attempt.run_id} was cancelled")


def end_attempt(
    connection: sa.Connection, attempt: Attempt, outcome: AttemptOutcome, error: str | None = None
) -> None:
    """Record how an attempt ended. The caller must hold the lock on the run."""
    connection.execute(
        sa.update(run_attempt)
        .where(run_attempt.c.run_id == attempt.run_id, run_attempt.c.number == attempt.number)
        .values(ended_at=sa.func.now(), outcome=outcome, error=error)
    )


def end_run(
    connection: sa.Connection,
    run_id: UUID,
    status: RunStatus,
    *,
    error: str | None = None,
    output_version_id: UUID | None = None,
) -> None:
    """Give a run its final status. The caller must hold the lock on the run."""
    connection.execute(
        sa.update(run)
        .where(run.c.id == run_id)
        .values(
            status=status,
            error=error,
            output_version_id=output_version_id,
            finished_at=sa.func.now(),
        )
    )


def succeed(connection: sa.Connection, attempt: Attempt, output_version_id: UUID) -> None:
    """End the attempt and its run successfully."""
    end_attempt(connection, attempt, AttemptOutcome.SUCCEEDED)
    end_run(connection, attempt.run_id, RunStatus.SUCCEEDED, output_version_id=output_version_id)


def count_attempts(connection: sa.Connection, run_id: UUID, outcome: AttemptOutcome) -> int:
    """Count the attempts of a run that ended in one way."""
    return connection.execute(
        sa.select(sa.func.count())
        .select_from(run_attempt)
        .where(run_attempt.c.run_id == run_id, run_attempt.c.outcome == outcome)
    ).scalar_one()
