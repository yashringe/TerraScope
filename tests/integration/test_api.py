from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import SecretStr

from terrascope.api.app import MAX_BODY_BYTES, create_app
from terrascope.domain.lifecycle import RunStatus
from terrascope.services.execution import RunExecutor
from terrascope.services.ingestion import KIND
from terrascope.services.system import System, assemble
from terrascope.storage import runs
from terrascope.storage.database import create_engine
from terrascope.storage.files import FileStore
from tests.integration.conftest import FakeDwd

KEY = "a-key-that-is-long-enough-for-tests"
AUTHORISED = {"Authorization": f"Bearer {KEY}"}
BODY = {
    "dataset_id": "dwd-daily-kl",
    "location_id": "03164",
    "start": "1991-01-01",
    "end": "2100-01-01",
}


@pytest.fixture
def system(
    engine: sa.Engine, files: FileStore, historical_sample: bytes, recent_sample: bytes
) -> System:
    return assemble(engine, files, FakeDwd(historical_sample, recent_sample).client())


@pytest.fixture
def client(system: System) -> Iterator[TestClient]:
    with TestClient(create_app(system, SecretStr(KEY)), raise_server_exceptions=False) as client:
        yield client


def start(client: TestClient, **headers: str) -> dict[str, Any]:
    response = client.post("/api/v1/ingestions", json=BODY, headers=AUTHORISED | headers)
    assert response.status_code == 202, response.text
    return dict(response.json())


def work(system: System, run_id: str) -> None:
    run = system.catalogue.run(UUID(run_id))
    with system.engine.connect() as connection:
        job_id = connection.execute(sa.text("SELECT max(job_id) FROM run")).scalar_one()
    executor = RunExecutor(system.engine, {KIND: system.ingestion.perform})
    executor.execute(run["id"], job_id, "test", lambda: False)


def problem(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body = dict(response.json())
    assert (body["status"], body["code"]) == (status, code)
    return body


def test_an_ingestion_can_be_followed_from_the_request_to_the_file(
    client: TestClient, system: System
) -> None:
    created = client.post("/api/v1/ingestions", json=BODY, headers=AUTHORISED)
    location = created.headers["location"]
    assert client.get(location).json()["status"] == "queued"
    work(system, created.json()["id"])

    run = client.get(location).json()
    assert run["status"] == "succeeded"
    assert [attempt["outcome"] for attempt in run["attempts"]] == ["succeeded"]
    version = client.get(f"/api/v1/dataset-versions/{run['output_version_id']}").json()
    assert version["run_id"] == run["id"]
    assert version["attribution"].startswith("Source: Deutscher Wetterdienst")
    assert version["origin"] == "observed"
    assert version["files_intact"] is True
    assert len(version["files"]) == 1
    assert version["summary"]["sources"][0]["regimes"]
    dataset = client.get("/api/v1/datasets/dwd-daily-kl").json()
    assert dataset["version_count"] == 1
    assert dataset["first_interval_start"] == version["first_interval_start"]
    listed = client.get("/api/v1/datasets/dwd-daily-kl/versions").json()
    assert [item["id"] for item in listed["items"]] == [version["id"]]


ANALYSIS = {
    "operation": "mean",
    "version_id": str(uuid4()),
    "location_id": "03164",
    "variable": "air_temperature_mean",
    "start": "1994-01-01",
    "end": "1995-01-01",
}
WRITES = [
    ("/api/v1/ingestions", BODY),
    ("/api/v1/runs", ANALYSIS),
    ("/api/v1/panels", {}),
    (
        f"/api/v1/panels/{uuid4()}/ingestions",
        {"dataset_id": "era5-hourly", "start": "2015-01-01", "end": "2016-01-01"},
    ),
    (f"/api/v1/runs/{uuid4()}/cancellation", None),
    (f"/api/v1/runs/{uuid4()}/reruns", None),
    ("/api/v1/assistant/sessions", {"message": "Did it get warmer in Kiel?"}),
    (f"/api/v1/assistant/sessions/{uuid4()}/messages", {"message": "yes"}),
]


@pytest.mark.parametrize(("path", "body"), WRITES)
@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {KEY}"}]
)
def test_every_write_needs_the_key(
    client: TestClient, path: str, body: Any, headers: dict[str, str]
) -> None:
    response = client.post(path, json=body, headers=headers)
    problem(response, 401, "invalid_key")
    assert response.headers["www-authenticate"] == "Bearer"
    assert client.get("/api/v1/runs").json()["items"] == []


def test_the_list_of_protected_routes_is_complete(client: TestClient) -> None:
    """Fails when someone adds a writing route without extending WRITES."""
    paths = client.get("/openapi.json").json()["paths"]
    writes = {path for path, item in paths.items() if item.keys() - {"get"}}
    assert writes == {
        "/api/v1/ingestions",
        "/api/v1/panels",
        "/api/v1/panels/{panel_id}/ingestions",
        "/api/v1/runs",
        "/api/v1/runs/{run_id}/cancellation",
        "/api/v1/runs/{run_id}/reruns",
        "/api/v1/assistant/sessions",
        "/api/v1/assistant/sessions/{session_id}/messages",
    }


def test_without_a_configured_key_nothing_can_be_written(system: System) -> None:
    with TestClient(create_app(system, None)) as client:
        for path, body in WRITES:
            problem(client.post(path, json=body, headers=AUTHORISED), 403, "read_only")
        assert client.get("/api/v1/runs").status_code == 200


@pytest.mark.parametrize(
    "change",
    [
        {"location_id": "3164"},
        {"location_id": "../../x"},
        {"start": "1980-01-01"},
        {"end": "1991-01-01"},
        {"start": "yesterday"},
        {"dataset_id": "other"},
        {"extra": 1},
        {"latitude": 50.8},
        {"dataset_id": "era5-hourly"},
    ],
)
def test_impossible_requests_are_refused_at_once(
    client: TestClient, change: dict[str, Any]
) -> None:
    response = client.post("/api/v1/ingestions", json=BODY | change, headers=AUTHORISED)
    problem(response, 422, "invalid_request")
    assert client.get("/api/v1/runs").json()["items"] == []


def test_an_idempotency_key_returns_the_original_run(client: TestClient) -> None:
    headers = {"Idempotency-Key": "abc"}
    assert start(client, **headers)["id"] == start(client, **headers)["id"]
    other = BODY | {"location_id": "00433"}
    response = client.post("/api/v1/ingestions", json=other, headers=AUTHORISED | headers)
    problem(response, 409, "conflict")


def test_runs_can_be_cancelled_once(client: TestClient) -> None:
    path = f"/api/v1/runs/{start(client)['id']}/cancellation"
    assert client.post(path, headers=AUTHORISED).json()["status"] == RunStatus.CANCELLED
    problem(client.post(path, headers=AUTHORISED), 409, "conflict")


def test_the_queue_cannot_be_flooded(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runs, "MAX_UNFINISHED_RUNS", 1)
    start(client)
    response = client.post("/api/v1/ingestions", json=BODY, headers=AUTHORISED)
    problem(response, 429, "queue_full")
    assert len(client.get("/api/v1/runs").json()["items"]) == 1


def test_pages_stay_stable_while_new_runs_arrive(client: TestClient) -> None:
    ids = [start(client)["id"] for _ in range(5)]
    first = client.get("/api/v1/runs", params={"limit": 2}).json()
    start(client)
    second = client.get("/api/v1/runs", params={"limit": 2, "cursor": first["next_cursor"]}).json()
    third = client.get("/api/v1/runs", params={"limit": 2, "cursor": second["next_cursor"]}).json()
    seen = [run["id"] for page in (first, second, third) for run in page["items"]]
    assert seen == ids[::-1]
    assert third["next_cursor"] is None


def test_runs_can_be_filtered_by_status(client: TestClient) -> None:
    start(client)
    assert len(client.get("/api/v1/runs", params={"status": "queued"}).json()["items"]) == 1
    assert client.get("/api/v1/runs", params={"status": "failed"}).json()["items"] == []


@pytest.mark.parametrize("cursor", ["x", "%00", "MjAyMHx4", "MjAyMC0wMS0wMXx4fHg="])
def test_an_invalid_cursor_is_an_input_error(client: TestClient, cursor: str) -> None:
    problem(client.get("/api/v1/runs", params={"cursor": cursor}), 422, "invalid_cursor")


@pytest.mark.parametrize(
    "path",
    [f"runs/{uuid4()}", f"dataset-versions/{uuid4()}", "datasets/x", "datasets/x/versions", "no"],
)
def test_unknown_things_are_not_found(client: TestClient, path: str) -> None:
    problem(client.get(f"/api/v1/{path}"), 404, "not_found")


def test_large_bodies_are_refused_before_the_key_is_checked(client: TestClient) -> None:
    def endless() -> Iterator[bytes]:
        for _ in range(MAX_BODY_BYTES // 1024 + 10):
            yield b" " * 1024

    problem(client.post("/api/v1/ingestions", content=endless()), 413, "body_too_large")


def test_variables_have_units(client: TestClient) -> None:
    items = client.get("/api/v1/variables").json()["items"]
    assert {item["name"]: item["unit"] for item in items} == {
        "air_temperature": "degC",
        "air_temperature_mean": "degC",
        "precipitation_sum": "mm",
        "vegetation_index": "1",
        "vegetation_index_area": "1",
    }


def test_health_reports_a_missing_database(client: TestClient, files: FileStore) -> None:
    assert client.get("/api/v1/health/ready").json() == {
        "status": "ok",
        "problems": [],
        "workers": 0,
    }
    nowhere = create_engine("postgresql+psycopg://user:hunter2@127.0.0.1:1/none")
    app = create_app(assemble(nowhere, files, FakeDwd(b"", b"").client()), None)
    with TestClient(app) as broken:
        assert broken.get("/api/v1/health/live").status_code == 200
        response = broken.get("/api/v1/health/ready")
        assert response.status_code == 503
        assert response.json()["problems"] == ["the database cannot be reached"]
        response = broken.get("/api/v1/runs")
        problem(response, 503, "database_unavailable")
        assert "hunter2" not in response.text


def test_unexpected_errors_reveal_nothing(
    client: TestClient, system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_: object) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(system.catalogue, "datasets", fail)
    body = problem(client.get("/api/v1/datasets"), 500, "internal_error")
    assert "secret" not in str(body)


def test_metrics_describe_the_work_of_all_processes(client: TestClient, system: System) -> None:
    work(system, start(client)["id"])
    start(client)
    lines = client.get("/metrics").text.splitlines()
    assert 'terrascope_unfinished_runs{kind="ingestion",status="queued"} 1.0' in lines
    assert 'terrascope_attempt_duration_seconds_count{kind="ingestion"} 1.0' in lines
    assert 'terrascope_attempt_duration_seconds_bucket{kind="ingestion",le="+Inf"} 1.0' in lines
    assert 'terrascope_damaged_files{state="missing"} 0.0' in lines
    assert "terrascope_workers 0.0" in lines
    waiting = next(line for line in lines if line.startswith("terrascope_oldest_wait_seconds "))
    assert 0 < float(waiting.split()[1]) < 60


def test_failures_are_counted_by_reason(client: TestClient, engine: sa.Engine) -> None:
    start(client)
    with engine.begin() as connection:
        connection.execute(
            sa.text("UPDATE run SET status = 'failed', error = 'attempts_exhausted: 5 failed'")
        )
    expected = 'terrascope_failed_runs_total{kind="ingestion",reason="attempts_exhausted"} 1.0'
    assert expected in client.get("/metrics").text.splitlines()
