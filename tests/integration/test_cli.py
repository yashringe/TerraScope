from datetime import date
from pathlib import Path

import pytest
import sqlalchemy as sa
from typer.testing import CliRunner, Result

from terrascope.cli import _follow, app
from terrascope.domain.errors import StorageError
from terrascope.domain.lifecycle import RunStatus
from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import RetrievalRequest
from terrascope.services.execution import RunExecutor
from terrascope.services.ingestion import KIND
from terrascope.services.system import assemble
from terrascope.storage.database import bind_storage
from terrascope.storage.files import FileStore
from terrascope.storage.versions import VersionStore
from tests.integration.conftest import DATASET, FakeDwd, new_attempt

INGEST = ["ingest", "03164", "1991-01-01", "2026-01-01", "--no-wait"]


pytestmark = pytest.mark.usefixtures("engine")


@pytest.fixture(autouse=True)
def settings(database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TERRASCOPE_DATABASE_URL", database_url)
    monkeypatch.setenv("TERRASCOPE_STORAGE_DIR", str(tmp_path / "storage"))


def call(*arguments: str) -> Result:
    return CliRunner().invoke(app, list(arguments))


def test_a_run_can_be_queued_shown_and_cancelled() -> None:
    assert "up to date" in call("migrate").output
    run_id = call(*INGEST).output.split()[1]
    assert f"{run_id}" in call("runs", "list").output
    shown = call("runs", "show", run_id).output
    assert "Request  ingestion" in shown
    assert "Status   queued" in shown
    assert "Cancelled" in call("runs", "cancel", run_id).output
    second = call("runs", "cancel", run_id)
    assert second.exit_code == 1
    assert "already ended as cancelled" in second.output


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["ingest", "3164", "1991-01-01", "2026-01-01"], "five digits"),
        (["ingest", "03164", "2026-01-01", "1991-01-01"], "must be before"),
        (["runs", "show", "6f8a7a0e-0000-4000-8000-000000000000"], "does not exist"),
    ],
)
def test_mistakes_give_one_line_and_no_traceback(arguments: list[str], message: str) -> None:
    result = call(*arguments)
    assert result.exit_code == 1
    assert message in result.output
    assert len(result.output.strip().splitlines()) == 1


def test_an_unreachable_database_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TERRASCOPE_DATABASE_URL", "postgresql+psycopg://u:hunter2@127.0.0.1:1/x")
    result = call("runs", "list")
    assert result.exit_code == 1
    assert "Is it running?" in result.output
    assert "hunter2" not in result.output


def test_reconcile_only_reports_unless_told_otherwise() -> None:
    assert "0 differences, nothing was changed" in call("reconcile").output


def test_the_wrong_storage_directory_is_refused(
    engine: sa.Engine, files: FileStore, tmp_path: Path
) -> None:
    bind_storage(engine, files)
    bind_storage(engine, files)
    with pytest.raises(StorageError, match="not the storage directory"):
        bind_storage(engine, FileStore(tmp_path / "other"))


def test_an_empty_directory_is_refused_if_the_database_already_has_files(
    engine: sa.Engine, files: FileStore, table: object, tmp_path: Path
) -> None:
    VersionStore(engine, files).publish(new_attempt(engine), DATASET, table, {})
    with pytest.raises(StorageError, match="different database"):
        bind_storage(engine, FileStore(tmp_path / "other"))
    bind_storage(engine, files)


def test_a_directory_of_another_database_is_refused(engine: sa.Engine, files: FileStore) -> None:
    bind_storage(engine, files)
    with engine.begin() as connection:
        connection.execute(sa.text("DELETE FROM installation"))
    with pytest.raises(StorageError, match="different database"):
        bind_storage(engine, files)


def test_waiting_ends_with_the_result_of_the_run(
    engine: sa.Engine, files: FileStore, historical_sample: bytes, recent_sample: bytes
) -> None:
    system = assemble(engine, files, FakeDwd(historical_sample, recent_sample).client())
    period = DatePeriod(date(1991, 1, 1), date(2100, 1, 1))
    run_id = system.ingestion.submit("dwd-daily-kl", RetrievalRequest("03164", period))

    def work(_: float) -> None:
        with engine.connect() as connection:
            job_id = connection.execute(sa.text("SELECT job_id FROM run")).scalar_one()
        RunExecutor(engine, {KIND: system.ingestion.perform}).execute(
            run_id, job_id, "test", lambda: False
        )

    assert _follow(system, run_id, sleep=work) == RunStatus.SUCCEEDED
