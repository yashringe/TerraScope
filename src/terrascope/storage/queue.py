"""The job queue: PostgreSQL tables managed by Procrastinate.

A run is the record of the work, and a job is only its transport. Every attempt gets a new
job, inserted in the transaction that changes the run. The two can therefore never disagree
about whether work is still to be done.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from procrastinate import App, SyncPsycopgConnector

from terrascope.domain.lifecycle import RunStatus
from terrascope.storage.schema import run

EXECUTE_RUN = "execute_run"
"""Name of the task that the worker registers."""


@dataclass(frozen=True, slots=True)
class Route:
    """Where the runs of one kind go, and which of them exclude each other."""

    queue: str
    lock: Callable[[dict[str, Any]], str | None]


ROUTES = {
    "panel": Route("analysis", lambda _: "panel"),
    "ingestion": Route("ingest", lambda parameters: f"ingestion:{parameters['dataset_id']}"),
    # One conversation at a time. An assistant waits for its calculations, and several of them
    # could otherwise fill the worker, so that no calculation could start.
    "assistant": Route("assistant", lambda _: "assistant"),
    # Analyses only read, so they can run at the same time. One of a whole panel needs much more
    # memory, so these wait for each other.
    "analysis": Route("analysis", lambda p: "panel_analysis" if "panel_id" in p else None),
}

# Never opened: every call uses the connection, and so the transaction, of its caller.
_app = App(connector=SyncPsycopgConnector())

_jobs = sa.table("procrastinate_jobs", sa.column("id"), sa.column("status", sa.Text))


def dispatch(
    connection: sa.Connection,
    run_id: UUID,
    not_before: datetime | None = None,
    status: RunStatus = RunStatus.QUEUED,
) -> int:
    """Queue a job for a run, and make it the only job that may execute the run."""
    row = connection.execute(
        sa.select(run.c.kind, run.c.parameters).where(run.c.id == run_id)
    ).one()
    route = ROUTES[row.kind]
    job_id = _app.configure_task(
        EXECUTE_RUN,
        queue=route.queue,
        lock=route.lock(row.parameters),
        # An "ordered" lock would let one run that waits for its retry block all others.
        lock_mode="mutex",
        schedule_at=not_before,
        connection=connection.connection.driver_connection,
    ).defer(run_id=str(run_id))
    connection.execute(
        sa.update(run).where(run.c.id == run_id).values(status=status, job_id=job_id)
    )
    return job_id


def withdraw(connection: sa.Connection, job_id: int) -> None:
    """Cancel a job that no worker has started. A job that is running is left alone."""
    _app.job_manager.cancel_job_by_id(job_id, connection=connection.connection.driver_connection)


def is_alive(connection: sa.Connection, job_id: int | None) -> bool:
    """Whether a job is waiting or being executed."""
    status = connection.execute(
        sa.select(sa.cast(_jobs.c.status, sa.Text)).where(_jobs.c.id == job_id)
    ).scalar_one_or_none()
    return status in ("todo", "doing")
