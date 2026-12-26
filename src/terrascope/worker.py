"""The worker process. Start it with ``python -m terrascope.worker``."""

import asyncio
import logging
import os
import socket
import sys
from dataclasses import dataclass
from uuid import UUID

import sqlalchemy as sa
from procrastinate import App, JobContext, PsycopgConnector
from procrastinate.exceptions import AlreadyEnqueued, ConnectorException
from procrastinate.jobs import Status

from terrascope.config import Settings
from terrascope.providers.dwd import HOST, DwdDailyProvider
from terrascope.providers.http import HttpClient
from terrascope.services import ingestion
from terrascope.services.execution import RunExecutor, recover_runs
from terrascope.storage.database import create_engine, driver_url, upgrade
from terrascope.storage.files import FileStore
from terrascope.storage.queue import EXECUTE_RUN
from terrascope.storage.reconcile import Reconciler

logger = logging.getLogger(__name__)

MAINTENANCE = "maintenance"
QUEUES = ["ingest", MAINTENANCE]
CONCURRENCY = 4
KEEP_JOBS_HOURS = 24 * 30


@dataclass(frozen=True, slots=True)
class Timing:
    """How fast failures are noticed. Tests use shorter times."""

    heartbeat: float = 10.0
    stalled_after: float = 30.0
    """Must be several heartbeats long, or a short database delay looks like a death."""

    shutdown: float = 30.0
    recovery_cron: str = "* * * * *"


def create_app(
    engine: sa.Engine,
    files: FileStore,
    executor: RunExecutor,
    timing: Timing,
) -> App:
    """Create the queue application with its tasks."""
    app = App(connector=PsycopgConnector(conninfo=driver_url(engine)))
    name = f"{socket.gethostname()}:{os.getpid()}"

    @app.task(name=EXECUTE_RUN, pass_context=True)
    def execute_run(context: JobContext, run_id: str) -> None:
        assert context.job.id is not None  # noqa: S101
        executor.execute(UUID(run_id), context.job.id, name, context.should_abort)

    @app.periodic(cron=timing.recovery_cron)
    @app.task(name="recover", queue=MAINTENANCE, queueing_lock="recover", lock="recover")
    async def recover(timestamp: int) -> None:  # noqa: ARG001
        await release_stalled_jobs(app, timing.stalled_after)
        await asyncio.to_thread(recover_runs, engine)

    @app.periodic(cron="7 * * * *")
    @app.task(name="reconcile", queue=MAINTENANCE, queueing_lock="reconcile", lock="reconcile")
    async def reconcile(timestamp: int) -> None:  # noqa: ARG001
        await _reconcile(verify_checksums=False)

    @app.periodic(cron="37 3 * * 0")
    @app.task(name="verify", queue=MAINTENANCE, queueing_lock="verify", lock="reconcile")
    async def verify(timestamp: int) -> None:  # noqa: ARG001
        await _reconcile(verify_checksums=True)
        await app.job_manager.delete_old_jobs(
            nb_hours=KEEP_JOBS_HOURS,
            include_failed=True,
            include_cancelled=True,
            include_aborted=True,
        )

    async def _reconcile(*, verify_checksums: bool) -> None:
        reconciler = Reconciler(engine, files)
        for finding in await asyncio.to_thread(reconciler.run, verify_checksums=verify_checksums):
            logger.warning("%s: %s", finding.action, finding.subject)

    return app


async def release_stalled_jobs(app: App, stalled_after: float) -> None:
    """Close the jobs of dead workers. Procrastinate finds them, but does not act on them.

    An open job would keep its lock, and no other ingestion of that dataset could start.
    """
    for job in await app.job_manager.get_stalled_jobs(seconds_since_heartbeat=stalled_after):
        logger.warning("job %s belongs to a dead worker", job.id)
        try:
            await app.job_manager.finish_job(job, Status.FAILED, delete_job=False)
        except ConnectorException:
            logger.info("job %s has ended in the meantime", job.id)


async def run_worker(app: App, timing: Timing) -> None:
    """Work until the process is asked to stop."""
    async with app.open_async():
        try:
            await app.tasks["reconcile"].defer_async(timestamp=0)
        except AlreadyEnqueued:
            logger.debug("reconciliation is already queued")
        await app.run_worker_async(
            queues=QUEUES,
            concurrency=CONCURRENCY,
            update_heartbeat_interval=timing.heartbeat,
            stalled_worker_timeout=timing.stalled_after,
            shutdown_graceful_timeout=timing.shutdown,
        )


def run(engine: sa.Engine, files: FileStore, http: HttpClient, timing: Timing) -> None:
    """Assemble the worker and block until it stops."""
    service = ingestion.IngestionService(engine, files, DwdDailyProvider(http))
    executor = RunExecutor(engine, {ingestion.KIND: service.perform})
    app = create_app(engine, files, executor, timing)
    # psycopg cannot use the event loop that Windows selects by default.
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    try:
        asyncio.run(run_worker(app, timing), loop_factory=loop_factory)
    except KeyboardInterrupt:
        logger.info("stopped")


def main() -> None:
    """Read the settings, upgrade the database and start working."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings()
    engine = create_engine(settings.database_url.get_secret_value())
    upgrade(engine)
    with HttpClient(frozenset({HOST})) as http:
        run(engine, FileStore(settings.storage_dir), http, Timing())
    engine.dispose()


if __name__ == "__main__":
    main()
