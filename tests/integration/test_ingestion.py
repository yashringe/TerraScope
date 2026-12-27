"""Ingest the recorded DWD files. Only the network and the worker process are replaced."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
import sqlalchemy as sa

from terrascope.domain.errors import RunConflictError
from terrascope.domain.lifecycle import AttemptOutcome, RunStatus, VersionState
from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import RetrievalRequest
from terrascope.providers.dwd import DwdDailyProvider
from terrascope.services import execution
from terrascope.services.downloads import Downloader
from terrascope.services.execution import RunExecutor, cancel, recover_runs
from terrascope.services.ingestion import KIND, IngestionService
from terrascope.storage import queue, runs
from terrascope.storage.files import FileStore
from terrascope.storage.schema import dataset_version, raw_retrieval, run, run_attempt
from terrascope.storage.versions import VersionStore
from tests.integration.conftest import FakeDwd

DATASET_ID = "dwd-daily-kl"
REQUEST = RetrievalRequest("03164", DatePeriod(date(1991, 1, 1), date(2100, 1, 1)))
JOBS = sa.text("SELECT status::text, scheduled_at, lock FROM procrastinate_jobs ORDER BY id")


class System:
    """Everything except the worker process, whose part is played by ``work``."""

    def __init__(self, engine: sa.Engine, files: FileStore, dwd: FakeDwd) -> None:
        self.engine = engine
        self.dwd = dwd
        self.service = IngestionService(
            engine,
            files,
            {DATASET_ID: DwdDailyProvider(dwd.client())},
            Downloader(engine, files),
        )
        self.executor = RunExecutor(engine, {KIND: self.service.perform})

    def submit(self, key: str | None = None) -> UUID:
        return self.service.submit(DATASET_ID, REQUEST, key)

    def work(self, run_id: UUID, *, stopping: bool = False) -> None:
        job_id = self.run(run_id).job_id
        self.executor.execute(run_id, job_id, "test", lambda: stopping)
        with self.engine.begin() as connection:
            finish = sa.text("UPDATE procrastinate_jobs SET status = 'succeeded' WHERE id = :id")
            connection.execute(finish, {"id": job_id})

    def run(self, run_id: UUID) -> sa.Row[Any]:
        with self.engine.connect() as connection:
            return connection.execute(sa.select(run).where(run.c.id == run_id)).one()

    def outcomes(self) -> list[str]:
        with self.engine.connect() as connection:
            query = sa.select(run_attempt.c.outcome).order_by(run_attempt.c.number)
            return list(connection.execute(query).scalars())

    def jobs(self) -> list[sa.Row[Any]]:
        with self.engine.connect() as connection:
            return list(connection.execute(JOBS).all())

    def lose_job(self) -> None:
        """What remains after ``release_stalled_jobs`` closed the job of a dead worker."""
        with self.engine.begin() as connection:
            connection.execute(sa.text("UPDATE procrastinate_jobs SET status = 'failed'"))


@pytest.fixture
def dwd(historical_sample: bytes, recent_sample: bytes) -> FakeDwd:
    return FakeDwd(historical_sample, recent_sample)


@pytest.fixture
def system(engine: sa.Engine, files: FileStore, dwd: FakeDwd) -> System:
    return System(engine, files, dwd)


def test_ingestion_stores_observations_with_their_origin(system: System, files: FileStore) -> None:
    run_id = system.submit()
    system.work(run_id)

    row = system.run(run_id)
    assert row.status == RunStatus.SUCCEEDED
    table = VersionStore(system.engine, files).read(row.output_version_id)
    with system.engine.connect() as connection:
        summary = connection.execute(sa.select(dataset_version.c.summary)).scalar_one()
        hashes = set(connection.execute(sa.select(raw_retrieval.c.sha256)).scalars())
    sources = summary["sources"]
    assert [source["role"] for source in sources] == ["historical", "recent"]
    assert table.num_rows == sum(s["rows"] for s in sources) - summary["replaced_rows"]
    assert {source["sha256"] for source in sources} == hashes
    assert all(files.get_raw(sha256) for sha256 in hashes)
    assert all(source["regimes"] for source in sources)


def test_repeating_an_ingestion_creates_no_duplicate(system: System) -> None:
    first, second = system.submit(), system.submit()
    system.work(first)
    system.work(second)
    assert system.run(first).output_version_id == system.run(second).output_version_id


def test_a_repeated_key_queues_no_second_job(system: System) -> None:
    assert system.submit("key") == system.submit("key")
    assert len(system.jobs()) == 1


def test_a_run_and_its_job_are_created_together_or_not_at_all(
    system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = queue.dispatch

    def dispatch_then_crash(*args: Any) -> None:
        original(*args)
        raise KeyboardInterrupt

    monkeypatch.setattr(queue, "dispatch", dispatch_then_crash)
    with pytest.raises(KeyboardInterrupt):
        system.submit()
    assert system.jobs() == []
    with system.engine.connect() as connection:
        assert connection.execute(sa.select(run)).all() == []


def test_a_transient_error_is_retried_later_without_repeating_downloads(system: System) -> None:
    run_id = system.submit()
    system.dwd.failures = {"recent": httpx.Response(503)}
    before = datetime.now(UTC)
    system.work(run_id)

    assert system.run(run_id).status == RunStatus.QUEUED
    retry = system.jobs()[-1]
    assert timedelta(seconds=15) <= retry.scheduled_at - before <= timedelta(seconds=50)
    system.dwd.failures = {}
    system.work(run_id)
    assert system.run(run_id).status == RunStatus.SUCCEEDED
    assert system.dwd.downloads == ["historical", "recent", "recent"]
    assert system.outcomes() == [AttemptOutcome.FAILED, AttemptOutcome.SUCCEEDED]


def test_a_run_that_waits_for_its_retry_does_not_block_others(system: System) -> None:
    waiting = system.submit()
    system.dwd.failures = {"historical": httpx.Response(503)}
    system.work(waiting)
    other = system.submit()
    with system.engine.begin() as connection:
        worker = connection.execute(sa.text("SELECT procrastinate_register_worker_v1()")).scalar()
        fetch = sa.text("SELECT id FROM procrastinate_fetch_job_v2(ARRAY['ingest'], :worker)")
        assert connection.execute(fetch, {"worker": worker}).scalar() == system.run(other).job_id


def test_a_retry_waits_as_long_as_the_provider_asks(system: System) -> None:
    run_id = system.submit()
    system.dwd.failures = {"historical": httpx.Response(429, headers={"Retry-After": "86400"})}
    before = datetime.now(UTC)
    system.work(run_id)
    assert system.jobs()[-1].scheduled_at - before >= timedelta(days=1)


def test_retries_end_after_five_failures(system: System) -> None:
    run_id = system.submit()
    system.dwd.failures = {"historical": httpx.Response(503)}
    for _ in range(execution.MAX_FAILED_ATTEMPTS):
        assert system.run(run_id).status == RunStatus.QUEUED
        system.work(run_id)
    row = system.run(run_id)
    assert row.status == RunStatus.FAILED
    assert row.error.startswith("attempts_exhausted: 5 failed")
    assert len(system.jobs()) == execution.MAX_FAILED_ATTEMPTS


def test_a_permanent_error_ends_the_run_with_its_reason(system: System) -> None:
    system.dwd.failures = {"historical": httpx.Response(404)}
    run_id = system.submit()
    system.work(run_id)
    row = system.run(run_id)
    assert row.status == RunStatus.FAILED
    assert "HTTP 404" in row.error
    assert row.finished_at is not None
    assert len(system.jobs()) == 1


def test_a_shutdown_returns_the_run_without_counting_a_failure(system: System) -> None:
    run_id = system.submit()
    system.work(run_id, stopping=True)
    assert system.outcomes() == [AttemptOutcome.INTERRUPTED]
    assert system.jobs()[-1].scheduled_at is None
    system.work(run_id)
    assert system.run(run_id).status == RunStatus.SUCCEEDED


def test_a_job_that_was_replaced_does_nothing(system: System) -> None:
    run_id = system.submit()
    old_job = system.run(run_id).job_id
    system.work(run_id, stopping=True)
    system.executor.execute(run_id, old_job, "late", lambda: False)
    assert system.run(run_id).status == RunStatus.QUEUED
    assert system.dwd.downloads == []


def test_a_waiting_run_is_cancelled_at_once(system: System) -> None:
    run_id = system.submit()
    assert cancel(system.engine, run_id) == RunStatus.CANCELLED
    assert [job.status for job in system.jobs()] == ["cancelled"]
    system.executor.execute(run_id, system.run(run_id).job_id, "late", lambda: False)
    assert system.dwd.downloads == []
    with pytest.raises(RunConflictError, match="already ended"):
        cancel(system.engine, run_id)


@pytest.mark.parametrize("moment", ["download", "publish"])
def test_a_running_run_stops_at_the_next_checkpoint(
    moment: str, system: System, files: FileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = system.submit()

    def cancel_now() -> None:
        assert cancel(system.engine, run_id) == RunStatus.RUNNING

    if moment == "download":
        original = system.dwd.archives["historical"]
        system.dwd.failures = {"historical": CancellingResponse(original, cancel_now)}
    else:
        stage = files.stage
        monkeypatch.setattr(files, "stage", lambda *a: (stage(*a), cancel_now())[0])
    system.work(run_id)

    assert system.run(run_id).status == RunStatus.CANCELLED
    assert system.outcomes() == [AttemptOutcome.CANCELLED]
    if moment == "download":
        assert system.dwd.downloads == ["historical"]  # the second file is never requested
    assert list(files.staging.iterdir()) == []
    with system.engine.connect() as connection:
        states = set(connection.execute(sa.select(dataset_version.c.state)).scalars())
    assert states <= {VersionState.FAILED}


class CancellingResponse(httpx.Response):
    """A successful download during which someone cancels the run."""

    def __init__(self, content: bytes, cancel_now: Any) -> None:
        super().__init__(200, stream=httpx.ByteStream(content))
        self._cancel_now = cancel_now

    def iter_bytes(self, chunk_size: int | None = None) -> Any:
        self._cancel_now()
        return super().iter_bytes(chunk_size)


def start_and_die(system: System, run_id: UUID) -> None:
    with system.engine.begin() as connection:
        runs.start_attempt(connection, run_id, "dead")
    system.lose_job()


def test_recovery_leaves_healthy_runs_alone(system: System) -> None:
    system.submit()
    assert recover_runs(system.engine) == []


def test_a_lost_run_is_queued_again_until_it_has_been_lost_three_times(system: System) -> None:
    run_id = system.submit()
    for _ in range(execution.MAX_LOST_ATTEMPTS):
        assert system.run(run_id).status == RunStatus.QUEUED
        start_and_die(system, run_id)
        assert recover_runs(system.engine) == [run_id]
    row = system.run(run_id)
    assert row.status == RunStatus.FAILED
    assert row.error == "attempts_exhausted: the worker was lost 3 times"
    assert system.outcomes() == [AttemptOutcome.LOST] * 3
    assert recover_runs(system.engine) == []


def test_a_run_that_lost_its_job_before_it_started_is_queued_again(system: System) -> None:
    run_id = system.submit()
    system.lose_job()
    assert recover_runs(system.engine) == [run_id]
    system.work(run_id)
    assert system.run(run_id).status == RunStatus.SUCCEEDED


def test_a_lost_run_that_was_cancelled_is_not_queued_again(system: System) -> None:
    run_id = system.submit()
    start_and_die(system, run_id)
    cancel(system.engine, run_id)
    recover_runs(system.engine)
    assert system.run(run_id).status == RunStatus.CANCELLED
