"""A panel of three synthetic stations, from the selection to the comparison of two sources."""

import json
import re
import zipfile
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import SecretStr
from typer.testing import CliRunner

from terrascope.analytics.panel import Criteria
from terrascope.api.app import create_app
from terrascope.cli import app
from terrascope.domain.errors import NotFoundError, ProviderPausedError, RunConflictError
from terrascope.domain.geography import Point
from terrascope.domain.periods import DatePeriod
from terrascope.providers import dwd, openmeteo
from terrascope.providers.base import Limit, RetrievalRequest
from terrascope.providers.http import HttpClient
from terrascope.providers.openmeteo.parser import PRECIPITATION, TEMPERATURE
from terrascope.services.downloads import Downloader
from terrascope.services.execution import RunExecutor, cancel, recover_runs
from terrascope.services.system import System, assemble
from terrascope.storage import calls, runs
from terrascope.storage.database import bind_storage
from terrascope.storage.files import FileStore
from terrascope.storage.schema import provider_call
from tests.conftest import ArchiveBuilder, data_row
from tests.unit.test_dwd_provider import entry

KEY = "a-key-that-is-long-enough-for-tests"
AUTHORISED = {"Authorization": f"Bearer {KEY}"}
STATIONS = {"00123": "Hessen", "00456": "Bayern", "00789": "Bayern"}
PERIOD = DatePeriod(date(2024, 1, 1), date(2024, 3, 1))
CRITERIA = Criteria(start=PERIOD.start, end=PERIOD.end)
ERA5, DWD = "era5-hourly", "dwd-daily-kl"
LIST_HEADER = (
    "Stations_id von_datum bis_datum Stationshoehe geoBreite geoLaenge Stationsname Bundesland"
)


def rename_station(archive: bytes, station: str) -> bytes:
    """Give the synthetic station 00123 another ID."""
    buffer = BytesIO()
    with zipfile.ZipFile(BytesIO(archive)) as source, zipfile.ZipFile(buffer, "w") as target:
        for name in source.namelist():
            text = re.sub(r"(?<!\d)(00)?123(?!\d)", station[2:], source.read(name).decode("latin1"))
            target.writestr(name.replace("00123", station), text.encode("latin1"))
    return buffer.getvalue()


class FakeServers:
    """DWD with three stations and Open-Meteo with constant weather."""

    def __init__(self, build: ArchiveBuilder) -> None:
        days = [PERIOD.start + timedelta(days=n) for n in range(PERIOD.days)]
        rows = [data_row(f"{day:%Y%m%d}", rain="2.4", temperature="5.0") for day in days]
        self.archives = {
            "00123": build(rows),
            "00456": rename_station(build(rows), "00456"),
            "00789": rename_station(build(rows[:40]), "00789"),
        }
        self.failures: dict[str, httpx.Response] = {}
        self.requests: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request.url.path)
        for part, response in self.failures.items():
            if part in str(request.url):
                return response
        if request.url.host == openmeteo.HOST:
            return httpx.Response(200, json=self._weather(request.url.params))
        name = request.url.path.rstrip("/").split("/")[-1]
        if name == "historical":
            files = [f"tageswerte_KL_{s}_19910101_20241231_hist.zip" for s in STATIONS]
            old = "tageswerte_KL_00001_19370101_19860630_hist.zip"
            return httpx.Response(200, text="".join(entry(file, 1000) for file in [*files, old]))
        if name == "recent":
            files = [f"tageswerte_KL_{s}_akt.zip" for s in STATIONS]
            return httpx.Response(200, text="".join(entry(file, 1000) for file in files))
        if name.endswith(".txt"):
            lines = [
                f"{station} 19910101 20241231            240     50.8113    8.76{n}8"
                f" Test {n}                    {state}                      Frei"
                for n, (station, state) in enumerate(STATIONS.items())
            ]
            return httpx.Response(200, text="\r\n".join([LIST_HEADER, "---", *lines]))
        return httpx.Response(200, content=self.archives[name.split("_")[2]])

    def _weather(self, params: httpx.QueryParams) -> dict[str, Any]:
        first = datetime.fromisoformat(params["start_date"])
        days = (datetime.fromisoformat(params["end_date"]) - first).days + 1
        times = [f"{first + timedelta(hours=h):%Y-%m-%dT%H:%M}" for h in range(24 * days)]
        return {
            "utc_offset_seconds": 0,
            "hourly_units": {TEMPERATURE: "°C", PRECIPITATION: "mm"},
            "hourly": {
                "time": times,
                TEMPERATURE: [6.0] * len(times),
                PRECIPITATION: [0.2] * len(times),
            },
        }

    def count(self, part: str) -> int:
        return sum(part in path for path in self.requests)

    def client(self) -> HttpClient:
        client = httpx.Client(transport=httpx.MockTransport(self))
        return HttpClient(frozenset({dwd.HOST, openmeteo.HOST}), client=client, max_attempts=1)


@pytest.fixture
def servers(build_archive: ArchiveBuilder) -> FakeServers:
    return FakeServers(build_archive)


@pytest.fixture
def system(engine: sa.Engine, files: FileStore, servers: FakeServers) -> System:
    return assemble(engine, files, servers.client())


@pytest.fixture
def client(system: System) -> Iterator[TestClient]:
    with TestClient(create_app(system, SecretStr(KEY))) as client:
        yield client


def work(
    system: System, run_id: UUID, should_stop: Callable[[], bool] = lambda: False
) -> dict[str, Any]:
    with system.engine.connect() as connection:
        query = sa.text("SELECT job_id FROM run WHERE id = :id")
        job_id = connection.execute(query, {"id": run_id}).scalar_one()
    RunExecutor(system.engine, system.handlers()).execute(run_id, job_id, "test", should_stop)
    return system.catalogue.run(run_id)


def work_all(system: System) -> None:
    while waiting := system.catalogue.runs(100, status="queued").items:
        for run in waiting:
            work(system, run["id"])


@pytest.fixture
def panel_id(system: System) -> UUID:
    run_id = system.panel.submit(CRITERIA)
    assert work(system, run_id)["status"] == "succeeded"
    return run_id


def progress(system: System, panel_id: UUID) -> dict[tuple[str, str], int]:
    items = system.catalogue.progress(panel_id)
    return {(item["dataset_id"], item["status"]): item["stations"] for item in items}


def test_the_selection_examines_every_active_station(system: System, panel_id: UUID) -> None:
    panel = system.panel.result(panel_id)
    assert [station.location_id for station in panel.stations] == list(STATIONS)
    assert [member.location_id for member in panel.members] == ["00456", "00123"]
    rejected = panel.stations[2]
    assert rejected.rejected_because == [
        "air_temperature_mean: 66.7% complete",
        "precipitation_sum: 66.7% complete",
    ]
    downloads = system.provenance.of_run(panel_id)["downloads"]
    assert len(downloads) == 1 + len(STATIONS)


def test_an_interrupted_selection_continues_with_the_next_station(
    system: System, servers: FakeServers
) -> None:
    run_id = system.panel.submit(CRITERIA)
    stopped = work(system, run_id, lambda: servers.count("KL_00456") > 0)
    assert (stopped["status"], stopped["result"]) == ("queued", None)
    assert work(system, run_id)["status"] == "succeeded"
    assert [servers.count(f"KL_{station}") for station in STATIONS] == [1, 1, 1]


def test_another_selection_reuses_the_final_files(
    system: System, servers: FakeServers, panel_id: UUID
) -> None:
    second = system.panel.submit(CRITERIA)
    assert work(system, second)["result"] == system.catalogue.run(panel_id)["result"]
    assert [servers.count(f"KL_{station}") for station in STATIONS] == [1, 1, 1]
    # The list of stations can change, so every selection needs the newest one.
    assert servers.count(".txt") == 2
    first, again = (system.provenance.of_run(run)["downloads"] for run in (panel_id, second))
    archives = [item for item in again if item["role"] == "historical"]
    assert archives == [item for item in first if item["role"] == "historical"]


def test_a_station_that_is_not_listed_fails_the_selection(
    system: System, servers: FakeServers
) -> None:
    servers.failures = {
        ".txt": httpx.Response(200, text=f"{LIST_HEADER}\r\n---\r\n"),
    }
    run = work(system, system.panel.submit(CRITERIA))
    assert run["status"] == "failed"
    assert "00123 is not in the station list" in run["error"]


def test_a_panel_is_retrieved_from_both_sources_and_compared(
    client: TestClient, system: System, panel_id: UUID
) -> None:
    period = {"start": "2024-01-01", "end": "2024-03-01"}
    path = f"/api/v1/panels/{panel_id}/ingestions"
    for dataset in (DWD, ERA5):
        response = client.post(path, json={"dataset_id": dataset} | period, headers=AUTHORISED)
        assert response.status_code == 202, response.text
    work_all(system)
    items = client.get(path).json()["items"]
    assert [(i["dataset_id"], i["status"], i["stations"]) for i in items] == [
        (DWD, "succeeded", 2),
        (ERA5, "succeeded", 2),
    ]

    version = {}
    for dataset in (DWD, ERA5):
        found = client.get(
            f"/api/v1/datasets/{dataset}/versions", params={"location_id": "00123"}
        ).json()["items"]
        assert [item["location_id"] for item in found] == ["00123"]
        version[dataset] = found[0]["id"]
    report = client.get(f"/api/v1/dataset-versions/{version[ERA5]}/quality-report").json()
    assert [v["expected"] for v in report["variables"]] == [60 * 24, 60 * 24]
    assert [v["with_value"] for v in report["variables"]] == [60 * 24, 60 * 24]

    body = {
        "operation": "compare",
        "station_version_id": version[DWD],
        "other_version_id": version[ERA5],
        "location_id": "00123",
        "variable": "precipitation_sum",
    }
    created = client.post("/api/v1/runs", json=body | period, headers=AUTHORISED)
    assert created.status_code == 202, created.text
    run = work(system, UUID(created.json()["id"]))
    assert run["status"] == "succeeded", run
    assert run["result"]["station_mean"] == pytest.approx(2.4)
    assert run["result"]["mean_difference"] == pytest.approx(2.4)
    assert run["result"]["validation_type"] == "internal_consistency"
    # The window of the last day ends on 1 March, after the last hour that was retrieved.
    assert run["result"]["days_without_other_value"] == 1
    roles = {item["role"] for item in system.provenance.of_run(run["id"])["inputs"]}
    assert roles == {"station", "other"}


def test_datasets_can_be_found_by_variable(client: TestClient, system: System) -> None:
    request = RetrievalRequest("00123", PERIOD, Point(50.8, 8.8))
    for dataset in (DWD, ERA5):
        work(system, system.ingestion.submit(dataset, request))

    def find(variable: str) -> list[str]:
        found = client.get("/api/v1/datasets", params={"variable": variable}).json()["items"]
        return [item["id"] for item in found]

    assert find("air_temperature") == [ERA5]
    assert find("precipitation_sum") == [DWD, ERA5]
    assert find("wind") == []


def test_repeating_the_command_retries_only_what_failed(
    system: System, servers: FakeServers, panel_id: UUID
) -> None:
    first = system.panel.ingest(panel_id, ERA5, PERIOD)
    assert system.panel.ingest(panel_id, ERA5, PERIOD) == first
    work(system, first[0])
    servers.failures = {openmeteo.HOST: httpx.Response(400, json={"error": True})}
    assert work(system, first[1])["status"] == "failed"
    assert progress(system, panel_id) == {(ERA5, "succeeded"): 1, (ERA5, "failed"): 1}

    servers.failures = {}
    second = system.panel.ingest(panel_id, ERA5, PERIOD)
    assert second[0] == first[0]
    assert second[1] != first[1]
    work_all(system)
    assert progress(system, panel_id) == {(ERA5, "succeeded"): 2}


def test_a_panel_must_be_finished_and_the_queue_must_have_room(
    system: System, panel_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(NotFoundError, match="panel"):
        system.panel.ingest(uuid4(), ERA5, PERIOD)
    with pytest.raises(NotFoundError, match="dataset 'x'"):
        system.panel.ingest(panel_id, "x", PERIOD)
    with pytest.raises(RunConflictError, match="is queued"):
        system.panel.ingest(system.panel.submit(CRITERIA), ERA5, PERIOD)
    monkeypatch.setattr(runs, "MAX_UNFINISHED_RUNS", 2)
    with pytest.raises(Exception, match="already unfinished"):
        system.panel.ingest(panel_id, ERA5, PERIOD)
    assert progress(system, panel_id) == {}


def spend(engine: sa.Engine, cost: float, ago: timedelta) -> None:
    with engine.begin() as connection:
        connection.execute(
            sa.insert(provider_call).values(
                host=openmeteo.HOST, cost=cost, called_at=datetime.now(UTC) - ago
            )
        )


def test_a_used_up_daily_budget_pauses_the_run_and_continues_it(
    system: System, servers: FakeServers
) -> None:
    period = DatePeriod(date(2023, 1, 1), date(2025, 1, 1))
    run_id = system.ingestion.submit(ERA5, RetrievalRequest("a", period, Point(50.8, 8.8)))
    # 26.07 calls are needed for 2023, and 26.14 for 2024. Only the first year fits.
    spend(system.engine, 8_970, timedelta(hours=20))
    run = work(system, run_id)
    assert (run["status"], run["error"]) == ("waiting", None)
    assert [attempt["outcome"] for attempt in run["attempts"]] == ["interrupted"]
    assert "limit" in run["attempts"][0]["error"]
    assert servers.count("/v1/archive") == 1
    with system.engine.connect() as connection:
        query = sa.text("SELECT scheduled_at FROM procrastinate_jobs ORDER BY id DESC LIMIT 1")
        resume = connection.execute(query).scalar_one()
    assert timedelta(hours=3.9) < resume - datetime.now(UTC) < timedelta(hours=4.1)
    assert recover_runs(system.engine) == []

    with system.engine.begin() as connection:
        connection.execute(sa.update(provider_call).values(called_at=sa.text("'2020-01-01'")))
    assert work(system, run_id)["status"] == "succeeded"
    # The third download is 1 January 2025, whose first value is the last rain of 2024.
    assert servers.count("/v1/archive") == 3


def test_a_waiting_run_can_be_cancelled_and_recovered(system: System) -> None:
    spend(system.engine, 9_000, timedelta(hours=20))
    request = RetrievalRequest("a", PERIOD, Point(50.8, 8.8))
    first, second = (system.ingestion.submit(ERA5, request) for _ in range(2))
    assert [work(system, run)["status"] for run in (first, second)] == ["waiting"] * 2
    assert cancel(system.engine, first) == "cancelled"
    with system.engine.begin() as connection:
        connection.execute(sa.text("UPDATE procrastinate_jobs SET status = 'failed'"))
    assert recover_runs(system.engine) == [second]
    assert system.catalogue.run(second)["status"] == "queued"


def test_the_provider_can_also_ask_for_the_pause(system: System, servers: FakeServers) -> None:
    servers.failures = {
        openmeteo.HOST: httpx.Response(429, json={"reason": "Daily API request limit exceeded."})
    }
    request = RetrievalRequest("a", PERIOD, Point(50.8, 8.8))
    run = work(system, system.ingestion.submit(ERA5, request))
    assert run["status"] == "waiting"
    with system.engine.connect() as connection:
        assert connection.execute(sa.select(provider_call.c.outcome)).scalar_one() == "limit"


def test_the_budget_counts_every_span_and_only_its_own_provider(engine: sa.Engine) -> None:
    limits = [(60, 10.0), (3600, 20.0)]
    host = openmeteo.HOST
    assert calls.reserve(engine, "other", 100.0, limits)[0] is not None
    assert calls.reserve(engine, host, 8.0, limits)[0] is not None
    call, wait = calls.reserve(engine, host, 3.0, limits)
    assert call is None
    assert 59 < wait <= 60
    assert calls.reserve(engine, host, 2.0, limits)[0] is not None
    spend(engine, 9.0, timedelta(minutes=50))
    call, wait = calls.reserve(engine, host, 2.0, [(3600, 20.0)])
    assert call is None
    assert 590 < wait <= 600
    # The two calls of the first minute cost 10. Only without all of them would 15 be possible.
    assert 3590 < calls.reserve(engine, host, 15.0, [(3600, 20.0)])[1] <= 3600


def test_a_short_pause_is_waited_for_and_a_long_one_ends_the_attempt(
    system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = system.ingestion.provider(ERA5)
    monkeypatch.setattr(type(provider), "limits", lambda _: [Limit(60, 10.0)])
    chunk = provider.plan(RetrievalRequest("a", PERIOD, Point(50.8, 8.8)))[0]
    spend(system.engine, 9.0, timedelta(seconds=30))
    run_id = system.ingestion.submit(ERA5, RetrievalRequest("a", PERIOD, Point(50.8, 8.8)))
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 3:
            with system.engine.begin() as connection:
                connection.execute(sa.delete(provider_call))

    checks: list[None] = []
    downloader = Downloader(system.engine, system.files, sleep)
    raw = downloader.get(run_id, provider, chunk, lambda: checks.append(None))
    assert json.loads(raw.content)["utc_offset_seconds"] == 0
    assert slept == [5.0] * 3
    assert len(checks) == 4

    monkeypatch.setattr(type(provider), "limits", lambda _: [Limit(3600, 1.0)])
    spend(system.engine, 9.0, timedelta(seconds=30))
    later = provider.plan(RetrievalRequest("b", PERIOD, Point(51.8, 8.8)))[0]
    with pytest.raises(ProviderPausedError) as paused:
        downloader.get(run_id, provider, later, lambda: None)
    assert paused.value.seconds > 3500


def test_metrics_show_the_providers_and_the_storage(client: TestClient, system: System) -> None:
    request = RetrievalRequest("00123", PERIOD, Point(50.8, 8.8))
    work(system, system.ingestion.submit(ERA5, request))
    lines = client.get("/metrics").text.splitlines()
    host = f'host="{openmeteo.HOST}"'
    assert f'terrascope_provider_calls_total{{{host},outcome="ok"}} 1.0' in lines
    assert f"terrascope_provider_duration_seconds_count{{{host}}} 1.0" in lines
    assert f'terrascope_stored_rows{{dataset="{ERA5}"}} 2880.0' in lines
    values = dict(line.rsplit(" ", 1) for line in lines if not line.startswith("#"))
    used = float(values[f'terrascope_provider_budget_used{{{host},span_seconds="86400"}}'])
    assert used == pytest.approx(61 / 14)
    assert float(values['terrascope_storage_bytes{area="raw"}']) > 0
    assert float(values['terrascope_storage_bytes{area="curated"}']) > 0
    received = float(values[f"terrascope_provider_received_bytes_total{{{host}}}"])
    assert received == float(values['terrascope_storage_bytes{area="raw"}'])


def test_the_report_is_a_page_that_runs_no_script(client: TestClient, panel_id: UUID) -> None:
    response = client.get(f"/api/v1/panels/{panel_id}/report")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["content-security-policy"].startswith("default-src 'none'")
    assert "Panel of 2 stations" in response.text
    for path in ("report", "ingestions"):
        assert client.get(f"/api/v1/panels/{uuid4()}/{path}").status_code == 404


def test_the_same_works_on_the_command_line(
    system: System,
    panel_id: UUID,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    bind_storage(system.engine, system.files)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TERRASCOPE_DATABASE_URL", database_url)
    monkeypatch.setenv("TERRASCOPE_STORAGE_DIR", str(system.files.root))

    def call(*arguments: str) -> str:
        result = CliRunner().invoke(app, list(arguments))
        assert result.exit_code == 0, result.output
        return result.output

    assert "queued" in call("panel", "ingest", str(panel_id), DWD, "2024-01-01", "2024-03-01")
    call("panel", "ingest", str(panel_id), ERA5, "2024-01-01", "2024-03-01")
    work_all(system)
    assert call("panel", "status", str(panel_id)).count("succeeded    2 stations") == 2
    assert "Chosen   2 of 3 active stations" in call("runs", "show", str(panel_id))
    assert "<!DOCTYPE html>" in call("panel", "report", str(panel_id))
    assert "Panel" in call("panel", "select", "--no-wait")
    version = {
        dataset: call("versions", dataset, "--station", "00456").split()[0]
        for dataset in (DWD, ERA5)
    }
    assert "60 of 60 values (100.0%)" in call("quality", version[DWD])
    period = ["2024-01-01", "2024-03-01", "--no-wait"]
    created = call("compare", version[DWD], version[ERA5], "00456", *period)
    run_id = created.split()[1]
    work(system, UUID(run_id))
    shown = call("runs", "show", run_id)
    assert "Differs  +1.00 degC on average" in shown
    place = ["--dataset", ERA5, "--latitude", "50.8", "--longitude", "8.8", "--no-wait"]
    assert "Run" in call("ingest", "a", "2024-01-01", "2024-03-01", *place)
