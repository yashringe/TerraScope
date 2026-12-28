"""Another program uses the calculations through MCP and gets what the API returns."""

import json
import os
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import anyio
import mcp_types as types
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from mcp import Client, StdioServerParameters
from mcp.shared.exceptions import MCPError
from pydantic import SecretStr

from terrascope.analytics.panel import Criteria
from terrascope.api.app import create_app
from terrascope.domain.geography import Point
from terrascope.mcp import tools
from terrascope.mcp.server import create_server
from terrascope.mcp.tools import Toolbox
from terrascope.providers.base import RetrievalRequest
from terrascope.services.system import System, assemble
from terrascope.storage.database import bind_storage
from terrascope.storage.files import FileStore
from tests.conftest import ArchiveBuilder
from tests.integration.test_assistant import count, unfinished, work_until_idle
from tests.integration.test_panel import AUTHORISED, DWD, ERA5, KEY, FakeServers, rename_station
from tests.integration.test_study import YEARS, make_archive

TEMPERATURE = "air_temperature_mean"
PERIOD = {"start": "2015-01-01", "end": "2021-01-01"}
REFERENCE = {"reference_start": "2015-01-01", "reference_end": "2021-01-01"}


@pytest.fixture
def system(engine: sa.Engine, files: FileStore, build_archive: ArchiveBuilder) -> System:
    servers = FakeServers(build_archive)
    servers.archives = {
        name: rename_station(make_archive(build_archive, shift), name)
        for name, shift in (("00123", 0.0), ("00456", 1.0), ("00789", -1.0))
    }
    return assemble(engine, files, servers.client())


@pytest.fixture
def panel_id(system: System) -> UUID:
    panel_id = system.panel.submit(Criteria(size=16, start=YEARS.start, end=YEARS.end))
    work_until_idle(system)
    system.panel.ingest(panel_id, DWD, YEARS, candidates=True)
    work_until_idle(system)
    return panel_id


@pytest.fixture
def client(system: System) -> Iterator[TestClient]:
    with TestClient(create_app(system, SecretStr(KEY))) as client:
        yield client


@contextmanager
def working(system: System) -> Iterator[None]:
    """A worker in the background."""
    stop = threading.Event()

    def run() -> None:
        while not stop.wait(0.05):
            work_until_idle(system)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


type Use = Callable[[Client], Any]


def connect(system: System, use: Use, *, wait: float = 30.0, mode: Any = "auto") -> Any:
    """Let ``use`` talk to the server as another program would."""

    async def run() -> Any:
        async with Client(create_server(Toolbox(system, wait)), mode=mode) as client:
            return await use(client)

    return anyio.run(run)


def call(system: System, name: str, arguments: dict[str, Any], wait: float = 30.0) -> Any:
    async def use(client: Client) -> types.CallToolResult:
        return await client.call_tool(name, arguments)

    return connect(system, use, wait=wait)


def read_failure(answer: types.CallToolResult) -> Any:
    assert answer.is_error
    (content,) = answer.content
    assert isinstance(content, types.TextContent)
    return json.loads(content.text)


def read(system: System, uri: str) -> Any:
    async def use(client: Client) -> Any:
        (contents,) = (await client.read_resource(uri)).contents
        assert isinstance(contents, types.TextResourceContents)
        return json.loads(contents.text)

    return connect(system, use)


def ask_api(system: System, client: TestClient, body: dict[str, Any]) -> dict[str, Any]:
    created = client.post("/api/v1/runs", json=body, headers=AUTHORISED)
    assert created.status_code == 202, created.text
    work_until_idle(system)
    document: dict[str, Any] = client.get(f"/api/v1/runs/{created.json()['id']}").json()
    assert document["status"] == "succeeded"
    return document


def test_every_calculation_equals_the_one_of_the_api(
    system: System, panel_id: UUID, client: TestClient
) -> None:
    found = call(system, "find_stations", {"place": "00123"}).structured_content
    (station,) = found["stations"]
    version_id = station["data"][0]["version_id"]
    assert found["panel"]["panel_id"] == str(panel_id)
    other = system.ingestion.submit(
        ERA5, RetrievalRequest(station["location_id"], YEARS, Point(50.81, 8.77))
    )
    work_until_idle(system)
    era5 = system.catalogue.run(other)["output_version_id"]

    where = {"version_id": version_id, "location_id": station["location_id"]}
    series = where | {"variable": TEMPERATURE} | PERIOD
    cases: dict[str, dict[str, Any]] = {
        "statistics": series,
        "seasonal_cycle": series,
        "trend_analysis": series | REFERENCE,
        "correlation": PERIOD
        | {
            "first": where | {"variable": TEMPERATURE},
            "second": where | {"variable": "precipitation_sum"},
        },
        "compare": PERIOD
        | {
            "station_version_id": version_id,
            "other_version_id": str(era5),
            "location_id": station["location_id"],
            "variable": TEMPERATURE,
        },
        "anomalies": {"panel_id": str(panel_id)} | PERIOD | REFERENCE,
        "regional_change": {"panel_id": str(panel_id), "panels": 20} | PERIOD | REFERENCE,
    }
    assert {t for t, tool in Toolbox(system).tools.items() if tool.starts_run} == set(cases)
    for name, arguments in cases.items():
        expected = ask_api(system, client, {"operation": name} | arguments)["result"]
        with working(system):
            answer = call(system, name, arguments)
        assert not answer.is_error, answer
        outcome = answer.structured_content
        assert outcome["status"] == "succeeded", outcome
        assert outcome["summary"]
        assert outcome["sources"]
        complete = read(system, outcome["result_uri"])
        assert complete == expected
        if outcome["result"] is None:
            assert len(json.dumps(expected)) > tools.MAX_RESULT
        else:
            assert outcome["result"] == expected
        # The run remembers its origin like every other one.
        path = f"/runs/{outcome['run_id']}/provenance"
        assert read(system, f"terrascope:/{path}") == client.get(f"/api/v1{path}").json()

    mean = ask_api(system, client, {"operation": "mean"} | series)["result"]
    statistics = ask_api(system, client, {"operation": "statistics"} | series)["result"]
    assert mean["value"] == pytest.approx(statistics["mean"])


@pytest.mark.usefixtures("panel_id")
def test_the_catalogue_equals_the_one_of_the_api(system: System, client: TestClient) -> None:
    expected = client.get("/api/v1/datasets").json()
    assert call(system, "search_datasets", {}).structured_content == expected
    assert call(system, "search_datasets", {"variable": "snow"}).structured_content["items"] == []
    dataset = client.get(f"/api/v1/datasets/{DWD}").json()
    metadata = call(system, "get_dataset_metadata", {"dataset_id": DWD})
    assert metadata.structured_content == dataset
    assert json.loads(metadata.content[0].text) == dataset
    assert read(system, f"terrascope://datasets/{DWD}") == dataset

    async def names(client: Client) -> set[str]:
        return {str(item.uri) for item in (await client.list_resources()).resources}

    assert connect(system, names) == {
        f"terrascope://datasets/{item['id']}" for item in expected["items"]
    }


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_old_and_new_programs_see_the_same_tools(system: System, mode: str) -> None:
    async def use(client: Client) -> tuple[Any, Any, str | None]:
        listed = (await client.list_tools()).tools
        templates = (await client.list_resource_templates()).resource_templates
        return listed, templates, client.instructions

    listed, templates, instructions = connect(system, use, mode=mode)
    assert {tool.name for tool in listed} == set(Toolbox(system).tools)
    assert len(templates) == 3
    assert "find_stations" in (instructions or "")
    hints = {tool.name: tool.annotations for tool in listed}
    assert hints["get_run"].read_only_hint
    assert not hints["statistics"].read_only_hint
    assert not any(hint.destructive_hint for hint in hints.values())


def test_a_long_calculation_is_fetched_later(system: System, panel_id: UUID) -> None:
    arguments = {"panel_id": str(panel_id)} | PERIOD | REFERENCE
    started = call(system, "anomalies", arguments, wait=0).structured_content
    assert started["status"] == "queued"
    assert started["result"] is started["result_uri"] is None
    assert "No worker is running" in started["message"]
    work_until_idle(system)
    ended = call(system, "get_run", {"run_id": started["run_id"]}).structured_content
    assert ended["status"] == "succeeded"
    assert ended["summary"]


def test_what_is_missing_and_what_is_wrong_is_named(system: System) -> None:
    before = count(system, "run")
    answer = call(system, "statistics", {"variable": TEMPERATURE, "start": "then", "x": "<b>"})
    assert answer.is_error
    # A client in TypeScript would check structured content against the schema of an answer.
    assert answer.structured_content is None
    failure = read_failure(answer)
    assert failure["code"] == "invalid_request"
    assert failure["missing_parameters"] == ["version_id", "location_id", "end"]
    assert {item["name"] for item in failure["invalid_parameters"]} == {"start", "x"}
    assert "<b>" not in json.dumps(failure)
    assert count(system, "run") == before


@pytest.mark.parametrize(
    ("name", "arguments", "code"),
    [
        ("get_run", {"run_id": str(uuid4())}, "not_found"),
        ("get_dataset_metadata", {"dataset_id": "../secret"}, "not_found"),
        ("get_dataset_metadata", {"dataset_id": "a\u0000b"}, "not_found"),
        ("search_datasets", {"variable": "a\u0000b"}, "invalid_request"),
        ("find_stations", {"place": "a\u0000b"}, None),
        ("regional_change", {"panel_id": str(uuid4())}, "not_found"),
        (
            "statistics",
            {"version_id": str(uuid4()), "location_id": "x", "variable": TEMPERATURE} | PERIOD,
            "not_found",
        ),
        (
            "statistics",
            {"version_id": str(uuid4()), "location_id": "\u0000", "variable": TEMPERATURE} | PERIOD,
            "invalid_request",
        ),
    ],
)
def test_unknown_things_are_an_answer_and_no_crash(
    system: System, name: str, arguments: dict[str, Any], code: str | None
) -> None:
    answer = call(system, name, arguments)
    assert (read_failure(answer)["code"] if answer.is_error else None) == code


def test_a_download_is_no_calculation(system: System, panel_id: UUID) -> None:
    answer = call(system, "get_run", {"run_id": str(panel_id)})
    assert read_failure(answer)["code"] == "not_found"


@pytest.mark.parametrize("place", ["Germany", "Marburg", "Atlantis", "Southern Germany"])
def test_a_place_without_data_is_explained(system: System, place: str) -> None:
    found = call(system, "find_stations", {"place": place}).structured_content
    assert found["message"]
    assert found["panel"] is None
    assert all(not station["data"] for station in found["stations"])


def test_an_unexpected_error_shows_no_details(
    system: System, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def break_down(*_: Any) -> None:
        raise RuntimeError("password=secret")

    monkeypatch.setattr(system.catalogue, "datasets", break_down)
    answer = call(system, "search_datasets", {})
    assert read_failure(answer)["code"] == "internal_error"
    assert "secret" not in str(answer)
    assert "password=secret" in caplog.text


def test_malformed_calls_are_errors_of_the_protocol(system: System) -> None:
    async def use(client: Client) -> None:
        with pytest.raises(MCPError, match="no such tool"):
            await client.call_tool("ingest", {})
        for uri in ("terrascope://runs/x/result", "terrascope://other", "file:///etc/passwd"):
            with pytest.raises(MCPError, match="no such resource"):
                await client.read_resource(uri)

    connect(system, use)


def test_the_command_speaks_only_the_protocol(
    system: System, panel_id: UUID, files: FileStore, database_url: str, tmp_path: Path
) -> None:
    """The real program over real pipes. Any other output would break the connection."""
    bind_storage(system.engine, files)
    settings = {
        "TERRASCOPE_DATABASE_URL": database_url,
        "TERRASCOPE_STORAGE_DIR": str(files.root),
    }
    server = StdioServerParameters(
        command=str(Path(sys.executable).with_name("terrascope")),
        args=["mcp"],
        env=dict(os.environ) | settings,
        cwd=tmp_path,
    )

    async def run() -> Any:
        async with Client(server) as client:
            found = await client.call_tool("find_stations", {"place": "Germany"})
            arguments = {"panel_id": str(panel_id), "panels": 20} | PERIOD | REFERENCE
            result = await client.call_tool("regional_change", arguments)
            return found.structured_content, result.structured_content

    with working(system):
        found, outcome = anyio.run(run)
    assert found["panel"]["panel_id"] == str(panel_id)
    assert outcome["status"] == "succeeded"
    assert not unfinished(system)
