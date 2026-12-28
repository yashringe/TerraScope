from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import SecretStr
from typer.testing import CliRunner

from terrascope.analytics.mean import MeanInputs
from terrascope.api.app import create_app
from terrascope.cli import app
from terrascope.domain.errors import NotFoundError, StaleAttemptError, VersionUnavailableError
from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import RetrievalRequest
from terrascope.services.execution import RunExecutor
from terrascope.services.system import System, assemble
from terrascope.storage.database import bind_storage
from terrascope.storage.files import FileStore, remove_tree
from terrascope.storage.schema import dataset_version, run_input
from tests.integration.conftest import FakeDwd, new_attempt

DAY = timedelta(days=1)
KEY = "a-key-that-is-long-enough-for-tests"
AUTHORISED = {"Authorization": f"Bearer {KEY}"}


@pytest.fixture
def system(
    engine: sa.Engine, files: FileStore, historical_sample: bytes, recent_sample: bytes
) -> System:
    return assemble(engine, files, FakeDwd(historical_sample, recent_sample).client())


@pytest.fixture
def client(system: System) -> Iterator[TestClient]:
    with TestClient(create_app(system, SecretStr(KEY))) as client:
        yield client


def work(system: System, run_id: UUID) -> dict[str, Any]:
    with system.engine.connect() as connection:
        query = sa.text("SELECT job_id FROM run WHERE id = :id")
        job_id = connection.execute(query, {"id": run_id}).scalar_one()
    RunExecutor(system.engine, system.handlers()).execute(run_id, job_id, "test", lambda: False)
    return system.catalogue.run(run_id)


@pytest.fixture
def version(system: System) -> dict[str, Any]:
    period = DatePeriod(date(1991, 1, 1), date(2100, 1, 1))
    run = work(system, system.ingestion.submit("dwd-daily-kl", RetrievalRequest("03164", period)))
    return system.catalogue.version(run["output_version_id"])


@pytest.fixture
def body(version: dict[str, Any], system: System) -> dict[str, Any]:
    """A period that the sample covers completely."""
    observations = system.analysis._versions.read(version["id"]).to_pandas()
    temperature = observations[observations["variable"] == "air_temperature_mean"].dropna(
        subset=["value"]
    )
    days = (temperature["interval_start"] + DAY / 2).dt.date
    start = max(days)
    return {
        "operation": "mean",
        "version_id": str(version["id"]),
        "location_id": "03164",
        "variable": "air_temperature_mean",
        "start": start.isoformat(),
        "end": (start + DAY).isoformat(),
    }


def test_a_mean_can_be_traced_back_to_the_downloaded_files(
    client: TestClient, system: System, version: dict[str, Any], body: dict[str, Any]
) -> None:
    created = client.post("/api/v1/runs", json=body, headers=AUTHORISED)
    assert created.status_code == 202, created.text
    assert created.json()["result"] is None
    work(system, UUID(created.json()["id"]))
    run = client.get(created.headers["location"]).json()
    assert run["status"] == "succeeded"
    assert run["result"]["unit"] == "degC"
    assert run["result"]["days_used"] == 1
    assert run["result"]["warnings"] == []

    origin = client.get(created.headers["location"] + "/provenance").json()
    assert origin["run"] == run
    assert origin["reproducibility"] == "stored"
    assert origin["software"]["packages"]["pandas"]
    assert origin["downloads"] == []
    [used] = origin["inputs"]
    assert used["version"]["content_hash"] == version["content_hash"]
    assert used["provenance"]["run"]["kind"] == "ingestion"
    downloads = used["provenance"]["downloads"]
    assert downloads
    assert all(item["url"].startswith("https://opendata.dwd.de/") for item in downloads)
    assert all(item["stored"] for item in downloads)
    path = f"/api/v1/dataset-versions/{version['id']}/provenance"
    assert client.get(path).json() == used["provenance"]


def test_the_same_analysis_gives_the_same_result(system: System, body: dict[str, Any]) -> None:
    inputs = MeanInputs.model_validate(body)
    first, second = (work(system, system.analysis.submit(inputs)) for _ in range(2))
    assert first["id"] != second["id"]
    assert first["result"] == second["result"]


def test_too_few_days_end_the_run_with_a_reason(system: System, body: dict[str, Any]) -> None:
    inputs = MeanInputs.model_validate(body | {"end": "2150-01-01"})
    run = work(system, system.analysis.submit(inputs))
    assert run["status"] == "insufficient_data"
    assert run["error"] is None
    assert run["result"]["value"] is None
    assert "80% are needed" in run["result"]["reason"]


def test_impossible_analyses_are_refused_at_once(client: TestClient, body: dict[str, Any]) -> None:
    before = len(client.get("/api/v1/runs").json()["items"])
    for change, status, code in [
        ({"variable": "precipitation_sum"}, 422, "invalid_request"),
        ({"operation": "magic"}, 422, "invalid_request"),
        ({"location_id": "\u0000"}, 422, "invalid_request"),
        ({"version_id": str(uuid4())}, 404, "not_found"),
    ]:
        response = client.post("/api/v1/runs", json=body | change, headers=AUTHORISED)
        assert (response.status_code, response.json()["code"]) == (status, code)
    assert len(client.get("/api/v1/runs").json()["items"]) == before


def test_an_unfinished_version_cannot_be_analysed(
    system: System, engine: sa.Engine, body: dict[str, Any], client: TestClient
) -> None:
    with engine.begin() as connection:
        connection.execute(sa.update(dataset_version).values(state="failed", failure_reason="test"))
    with pytest.raises(VersionUnavailableError, match="is failed"):
        system.analysis.submit(MeanInputs.model_validate(body))
    response = client.post("/api/v1/runs", json=body, headers=AUTHORISED)
    assert (response.status_code, response.json()["code"]) == (409, "version_unavailable")
    with engine.connect() as connection:
        assert connection.execute(sa.select(run_input)).all() == []


def test_a_damaged_version_fails_the_run_instead_of_giving_a_number(
    system: System, body: dict[str, Any]
) -> None:
    remove_tree(system.files.curated)
    run = work(system, system.analysis.submit(MeanInputs.model_validate(body)))
    assert run["status"] == "failed"
    assert run["result"] is None
    assert "missing or damaged" in run["error"]


def test_a_lost_download_is_not_called_repeatable(
    system: System, version: dict[str, Any], body: dict[str, Any]
) -> None:
    run = work(system, system.analysis.submit(MeanInputs.model_validate(body)))
    for path in list(system.files.raw.rglob("*")):
        if path.is_file():
            path.unlink()
    assert system.provenance.of_version(version["id"])["reproducibility"] == "download_again"
    # The analysis reads only the stored version, so it can still be repeated.
    assert system.provenance.of_run(run["id"])["reproducibility"] == "stored"


def test_a_run_that_nobody_started_promises_nothing(system: System, body: dict[str, Any]) -> None:
    origin = system.provenance.of_run(system.analysis.submit(MeanInputs.model_validate(body)))
    assert origin["software"] is None
    assert origin["reproducibility"] is None
    with pytest.raises(NotFoundError):
        system.provenance.of_run(uuid4())


def test_the_operations_describe_their_inputs(client: TestClient) -> None:
    operations = {item["name"]: item for item in client.get("/api/v1/operations").json()["items"]}
    assert set(operations) == {
        "mean",
        "compare",
        "statistics",
        "seasonal_cycle",
        "trend_analysis",
        "correlation",
        "anomalies",
        "regional_change",
    }
    assert "version_id" in operations["mean"]["inputs"]["required"]
    assert "days_absent" in operations["mean"]["result"]["properties"]
    assert operations["regional_change"]["inputs"]["required"] == ["panel_id"]


def test_the_command_line_shows_the_origin(
    system: System,
    version: dict[str, Any],
    body: dict[str, Any],
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    bind_storage(system.engine, system.files)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TERRASCOPE_DATABASE_URL", database_url)
    monkeypatch.setenv("TERRASCOPE_STORAGE_DIR", str(system.files.root))
    period = [body["start"], body["end"]]
    command = ["mean", str(version["id"]), "03164", *period, "--no-wait"]
    queued = CliRunner().invoke(app, command)
    assert queued.exit_code == 0, queued.output
    run_id = queued.output.split()[1]
    work(system, UUID(run_id))
    shown = CliRunner().invoke(app, ["runs", "show", run_id]).output
    assert "degC" in shown
    assert "1 of 1 used" in shown
    origin = CliRunner().invoke(app, ["provenance", run_id]).output
    assert version["content_hash"] in origin
    assert "Download https://opendata.dwd.de/" in origin
    assert "exactly" in origin
    assert CliRunner().invoke(app, ["provenance", str(version["id"])]).exit_code == 0
    refused = CliRunner().invoke(app, [*command, "--variable", "precipitation_sum"])
    assert refused.exit_code == 1
    assert refused.output.strip().endswith("summed and not averaged")
    assert len(refused.output.strip().splitlines()) == 1


def test_an_attempt_that_was_replaced_cannot_store_its_result(
    system: System, body: dict[str, Any]
) -> None:
    run_id = system.analysis.submit(MeanInputs.model_validate(body))
    old = new_attempt(system.engine, run_id)
    new_attempt(system.engine, run_id)
    with pytest.raises(StaleAttemptError):
        system.analysis.perform(old, body, lambda: None)
    run = system.catalogue.run(run_id)
    assert (run["status"], run["result"]) == ("running", None)
