"""Real worker processes that are stopped, killed and frozen."""

import itertools
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TextIO
from uuid import UUID

import pytest
import sqlalchemy as sa

from terrascope.domain.lifecycle import AttemptOutcome, RunStatus
from terrascope.providers.dwd import DwdDailyProvider
from terrascope.services.ingestion import IngestionService
from terrascope.storage.files import FileStore
from terrascope.storage.schema import dataset_version, run, run_attempt
from tests.integration.conftest import FakeDwd
from tests.integration.test_ingestion import REQUEST

ROOT = Path(__file__).parents[2]
StartWorker = Callable[..., subprocess.Popen[str]]
posix_only = pytest.mark.skipif(os.name == "nt", reason="uses POSIX signals")


@pytest.fixture
def start_worker(database_url: str, files: FileStore, tmp_path: Path) -> Iterator[StartWorker]:
    processes: list[tuple[subprocess.Popen[str], TextIO]] = []

    def start(*arguments: str) -> subprocess.Popen[str]:
        log = (tmp_path / f"worker-{len(processes)}.log").open("w")
        command = [sys.executable, "-m", "tests.integration.worker_process"]
        process = subprocess.Popen(  # noqa: S603
            [*command, database_url, str(files.root), *arguments],
            cwd=ROOT,
            stdout=log,
            stderr=log,
            text=True,
        )
        processes.append((process, log))
        return process

    yield start
    for process, log in processes:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        log.close()
        print(Path(log.name).read_text())


@pytest.fixture
def submit(engine: sa.Engine, files: FileStore) -> Callable[[], UUID]:
    service = IngestionService(engine, files, DwdDailyProvider(FakeDwd(b"", b"").client()))
    return lambda: service.submit(REQUEST)


def wait_for(condition: Callable[[], Any], seconds: float = 20.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def status(engine: sa.Engine, run_id: UUID) -> str:
    with engine.connect() as connection:
        return connection.execute(sa.select(run.c.status).where(run.c.id == run_id)).scalar_one()


def outcomes(engine: sa.Engine) -> list[str]:
    with engine.connect() as connection:
        query = sa.select(run_attempt.c.outcome).order_by(run_attempt.c.number)
        return list(connection.execute(query).scalars())


def test_a_worker_performs_queued_runs_one_at_a_time_per_dataset(
    engine: sa.Engine, start_worker: StartWorker, submit: Callable[[], UUID]
) -> None:
    ids = [submit() for _ in range(3)]
    start_worker()
    wait_for(lambda: all(status(engine, i) == RunStatus.SUCCEEDED for i in ids))
    with engine.connect() as connection:
        spans = connection.execute(
            sa.select(run_attempt.c.started_at, run_attempt.c.ended_at).order_by(
                run_attempt.c.started_at
            )
        ).all()
    assert all(earlier.ended_at <= later.started_at for earlier, later in itertools.pairwise(spans))


def test_a_killed_worker_is_replaced(
    engine: sa.Engine, start_worker: StartWorker, submit: Callable[[], UUID], tmp_path: Path
) -> None:
    pause = tmp_path / "pause"
    first = start_worker(str(pause))
    run_id = submit()
    wait_for(pause.exists)
    first.kill()

    start_worker()
    wait_for(lambda: status(engine, run_id) == RunStatus.SUCCEEDED)
    assert outcomes(engine) == [AttemptOutcome.LOST, AttemptOutcome.SUCCEEDED]


@posix_only
def test_a_frozen_worker_that_wakes_up_changes_nothing(
    engine: sa.Engine, start_worker: StartWorker, submit: Callable[[], UUID], tmp_path: Path
) -> None:
    pause = tmp_path / "pause"
    frozen = start_worker(str(pause))
    run_id = submit()
    wait_for(pause.exists)
    frozen.send_signal(signal.SIGSTOP)

    start_worker()
    wait_for(lambda: status(engine, run_id) == RunStatus.SUCCEEDED)
    pause.unlink()
    frozen.send_signal(signal.SIGCONT)
    log = tmp_path / "worker-0.log"
    wait_for(lambda: "result discarded" in log.read_text())
    assert outcomes(engine) == [AttemptOutcome.LOST, AttemptOutcome.SUCCEEDED]
    with engine.connect() as connection:
        assert len(connection.execute(sa.select(dataset_version)).all()) == 1


@posix_only
def test_a_stopped_worker_returns_its_run(
    engine: sa.Engine, start_worker: StartWorker, submit: Callable[[], UUID], tmp_path: Path
) -> None:
    pause = tmp_path / "pause"
    first = start_worker(str(pause))
    run_id = submit()
    wait_for(pause.exists)
    first.send_signal(signal.SIGTERM)
    time.sleep(1.0)  # longer than the shutdown time, so the job is asked to abort
    pause.unlink()
    assert first.wait(timeout=20) == 0
    assert status(engine, run_id) == RunStatus.QUEUED
    assert outcomes(engine) == [AttemptOutcome.INTERRUPTED]

    start_worker()
    wait_for(lambda: status(engine, run_id) == RunStatus.SUCCEEDED)
