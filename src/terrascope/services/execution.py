"""Executing runs: what happens after success, failure, cancellation or a crash.

The queue library could retry jobs itself. TerraScope decides instead, because ending the
attempt and queueing the next job must be one transaction. With two, a crash between them
would leave a run that nobody works on.
"""

import logging
import random
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from terrascope.domain.errors import (
    NotFoundError,
    ProviderPausedError,
    RunCancelledError,
    RunConflictError,
    StaleAttemptError,
    TransientProviderError,
    WorkerStoppingError,
)
from terrascope.domain.lifecycle import FINAL_RUN_STATUSES, AttemptOutcome, RunStatus
from terrascope.storage import queue, runs
from terrascope.storage.runs import Attempt
from terrascope.storage.schema import run

logger = logging.getLogger(__name__)

MAX_FAILED_ATTEMPTS = 5
MAX_LOST_ATTEMPTS = 3
"""Lower than for failures, because a job that kills its worker also harms other jobs."""

FIRST_DELAY = 30.0

UNFINISHED = (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.WAITING)

Checkpoint = Callable[[], None]
"""Raises an exception if the attempt should stop. Called between units of work."""

Work = Callable[[Attempt, dict[str, Any], Checkpoint], object]
"""Performs one attempt with the parameters of the run, and ends the run when it succeeds."""


class RunExecutor:
    """Performs attempts and records their outcome.

    Args:
        engine: Database that holds the runs and the queue.
        handlers: The work to do for each kind of run.
    """

    def __init__(self, engine: sa.Engine, handlers: Mapping[str, Work]) -> None:
        self._engine = engine
        self._handlers = handlers

    def execute(
        self, run_id: UUID, job_id: int, worker: str, should_stop: Callable[[], bool]
    ) -> None:
        """Perform one attempt. Errors of the work are recorded in the run, not raised."""
        try:
            with self._engine.begin() as connection:
                attempt = runs.start_attempt(connection, run_id, worker, job_id)
                row = connection.execute(
                    sa.select(run.c.kind, run.c.parameters).where(run.c.id == run_id)
                ).one()
        except RunConflictError as conflict:
            logger.info("nothing to do: %s", conflict)
            return

        def checkpoint() -> None:
            if should_stop():
                raise WorkerStoppingError("the worker is shutting down")
            with self._engine.begin() as connection:
                runs.require_current(connection, attempt)

        try:
            try:
                checkpoint()
                self._handlers[row.kind](attempt, row.parameters, checkpoint)
            except Exception as error:
                self._record(attempt, error)
        except StaleAttemptError as stale:
            # Another attempt owns the run now, so _record refused to change its status.
            logger.warning("result discarded: %s", stale)

    def _record(self, attempt: Attempt, error: Exception) -> None:
        text = f"{type(error).__name__}: {error}"
        with self._engine.begin() as connection:
            if runs.lock_current(connection, attempt) or isinstance(error, RunCancelledError):
                runs.end_attempt(connection, attempt, AttemptOutcome.CANCELLED)
                runs.end_run(connection, attempt.run_id, RunStatus.CANCELLED)
            elif isinstance(error, WorkerStoppingError):
                runs.end_attempt(connection, attempt, AttemptOutcome.INTERRUPTED)
                queue.dispatch(connection, attempt.run_id)
            elif isinstance(error, ProviderPausedError):
                runs.end_attempt(connection, attempt, AttemptOutcome.INTERRUPTED, text)
                resume = datetime.now(UTC) + timedelta(seconds=error.seconds)
                queue.dispatch(connection, attempt.run_id, resume, RunStatus.WAITING)
            elif isinstance(error, TransientProviderError | sa.exc.OperationalError):
                runs.end_attempt(connection, attempt, AttemptOutcome.FAILED, text)
                failed = runs.count_attempts(connection, attempt.run_id, AttemptOutcome.FAILED)
                if failed >= MAX_FAILED_ATTEMPTS:
                    text = f"attempts_exhausted: {failed} failed, last {text}"
                    runs.end_run(connection, attempt.run_id, RunStatus.FAILED, error=text)
                else:
                    delay = retry_delay(failed, getattr(error, "retry_after", None))
                    queue.dispatch(connection, attempt.run_id, datetime.now(UTC) + delay)
            else:
                logger.error("run %s failed", attempt.run_id, exc_info=error)
                runs.end_attempt(connection, attempt, AttemptOutcome.FAILED, text)
                runs.end_run(connection, attempt.run_id, RunStatus.FAILED, error=text)


def retry_delay(failed: int, retry_after: float | None) -> timedelta:
    """Wait longer after each failure, and never less than the provider asked for."""
    backoff = FIRST_DELAY * 2 ** (failed - 1) * random.uniform(0.5, 1.5)  # noqa: S311
    return timedelta(seconds=max(backoff, retry_after or 0.0))


def cancel(engine: sa.Engine, run_id: UUID) -> RunStatus:
    """Cancel a run that is waiting, or ask a running one to stop at its next checkpoint.

    Returns:
        The status afterwards. ``running`` means that the request has been recorded.

    Raises:
        NotFoundError: If the run does not exist.
        RunConflictError: If the run has already ended.
    """
    with engine.begin() as connection:
        row = _lock(connection, run_id)
        if row is None:
            raise NotFoundError(f"run {run_id} does not exist")
        if row.status in FINAL_RUN_STATUSES:
            raise RunConflictError(f"run {run_id} has already ended as {row.status}")
        connection.execute(
            sa.update(run).where(run.c.id == run_id).values(cancel_requested_at=sa.func.now())
        )
        if row.status == RunStatus.RUNNING:
            return RunStatus.RUNNING
        if row.job_id is not None:
            queue.withdraw(connection, row.job_id)
        runs.end_run(connection, run_id, RunStatus.CANCELLED)
        return RunStatus.CANCELLED


def recover_runs(engine: sa.Engine) -> list[UUID]:
    """Find runs that nobody works on, and queue them again or end them.

    This looks at runs, not at jobs. It therefore also helps when the queue lost a job for a
    reason that nobody thought of.
    """
    unfinished = sa.select(run.c.id).where(run.c.status.in_(UNFINISHED))
    with engine.connect() as connection:
        candidates = list(connection.execute(unfinished).scalars())
    recovered = []
    for run_id in candidates:
        with engine.begin() as connection:
            if _recover(connection, run_id):
                recovered.append(run_id)
    return recovered


def _recover(connection: sa.Connection, run_id: UUID) -> bool:
    row = _lock(connection, run_id)
    if row is None or row.status not in UNFINISHED:
        return False
    if queue.is_alive(connection, row.job_id):
        return False

    if row.status == RunStatus.RUNNING:
        attempt = Attempt(run_id, row.current_attempt)
        runs.end_attempt(connection, attempt, AttemptOutcome.LOST)
        logger.warning("attempt %d of run %s was lost", attempt.number, run_id)
    lost = runs.count_attempts(connection, run_id, AttemptOutcome.LOST)
    if row.cancel_requested_at is not None:
        runs.end_run(connection, run_id, RunStatus.CANCELLED)
    elif lost >= MAX_LOST_ATTEMPTS:
        text = f"attempts_exhausted: the worker was lost {lost} times"
        runs.end_run(connection, run_id, RunStatus.FAILED, error=text)
    else:
        queue.dispatch(connection, run_id)
    return True


def _lock(connection: sa.Connection, run_id: UUID) -> sa.Row[Any] | None:
    return connection.execute(
        sa.select(run).where(run.c.id == run_id).with_for_update()
    ).one_or_none()
