"""A study through the real services: panel, downloads, analysis, report and repetition."""

import math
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

from terrascope.analytics.panel import Criteria
from terrascope.analytics.study import AnomalyInputs, ChangeInputs
from terrascope.api.app import create_app
from terrascope.cli import app
from terrascope.domain.errors import MissingDataError, RunConflictError
from terrascope.domain.geography import Point
from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import RetrievalRequest
from terrascope.services.analysis import summarise_changes
from terrascope.services.system import System, assemble
from terrascope.storage import runs
from terrascope.storage.database import bind_storage
from terrascope.storage.files import FileStore
from tests.conftest import ArchiveBuilder, data_row
from tests.integration.test_panel import (
    AUTHORISED,
    DWD,
    ERA5,
    KEY,
    FakeServers,
    rename_station,
    work,
    work_all,
)

YEARS = DatePeriod(date(2015, 1, 1), date(2021, 1, 1))
STUDY = {
    "operation": "regional_change",
    "start": "2015-01-01",
    "end": "2021-01-01",
    "reference_start": "2015-01-01",
    "reference_end": "2021-01-01",
    "panels": 20,
}


def make_archive(build: ArchiveBuilder, shift: float, period: DatePeriod = YEARS) -> bytes:
    """Years that warm by 5 °C per decade, with seasons and a wet day in every four."""
    rows = []
    for number in range(period.days):
        day = period.start + timedelta(days=number)
        temperature = 9 + shift + 8 * math.sin((number / 365.25 - 0.3) * 2 * math.pi)
        temperature += number / 730.5
        rain = 0.0 if number % 4 else 8.0 + (number * 7919 % 13) / 10 + number / 1000
        rows.append(data_row(f"{day:%Y%m%d}", rain=f"{rain:.1f}", temperature=f"{temperature:.1f}"))
    return build(rows)


@pytest.fixture
def servers(build_archive: ArchiveBuilder) -> FakeServers:
    servers = FakeServers(build_archive)
    servers.archives = {
        name: rename_station(make_archive(build_archive, shift), name)
        for name, shift in (("00123", 0.0), ("00456", 1.0), ("00789", -1.0))
    }
    return servers


@pytest.fixture
def system(engine: sa.Engine, files: FileStore, servers: FakeServers) -> System:
    return assemble(engine, files, servers.client())


@pytest.fixture
def client(system: System) -> Iterator[TestClient]:
    with TestClient(create_app(system, SecretStr(KEY))) as client:
        yield client


@pytest.fixture
def panel_id(system: System) -> UUID:
    run_id = system.panel.submit(Criteria(size=16, start=YEARS.start, end=YEARS.end))
    assert work(system, run_id)["status"] == "succeeded"
    return run_id


@pytest.fixture
def stations(panel_id: UUID, system: System) -> None:
    system.panel.ingest(panel_id, DWD, YEARS, candidates=True)
    work_all(system)


@pytest.fixture
def study(panel_id: UUID, system: System, stations: None) -> dict[str, Any]:  # noqa: ARG001
    """A finished study with only the stations. Three stations in two states are the panel."""
    inputs = ChangeInputs.model_validate(STUDY | {"panel_id": str(panel_id)})
    return work(system, system.analysis.submit(inputs))


def test_a_study_needs_the_stations_of_its_panel(client: TestClient, panel_id: UUID) -> None:
    body = STUDY | {"panel_id": str(panel_id)}
    response = client.post("/api/v1/runs", json=body, headers=AUTHORISED)
    assert (response.status_code, response.json()["code"]) == (409, "data_missing")
    assert f"panel ingest {panel_id} dwd-daily-kl 2015-01-01 2021-01-01" in response.text
    unknown = client.post(
        "/api/v1/runs", json=body | {"panel_id": str(uuid4())}, headers=AUTHORISED
    )
    assert unknown.status_code == 404


def test_a_study_finds_the_planted_change_and_shows_it(
    client: TestClient, study: dict[str, Any]
) -> None:
    assert study["status"] == "succeeded", study["error"]
    temperature, rain = study["result"]["findings"]
    # Normals from the same six years contain the change, so the slope is 4% too small.
    assert temperature["change"]["per_decade"] == pytest.approx(4.8, abs=0.05)
    assert temperature["change"]["change"] == pytest.approx(2.88, abs=0.05)
    assert temperature["sensitivity"]["not_tested"] == ["data source"]
    assert rain["change"]["unit"] == "mm per year"

    page = client.get(f"/api/v1/runs/{study['id']}/report")
    assert page.status_code == 200
    assert page.headers["content-security-policy"].startswith("default-src 'none'")
    assert "Temperature rose by 2.8" in page.text
    assert "Deutscher Wetterdienst" in page.text
    origin = client.get(f"/api/v1/runs/{study['id']}/provenance").json()
    assert {item["role"] for item in origin["inputs"]} == {
        "station:00123",
        "station:00456",
        "station:00789",
    }
    assert origin["reproducibility"] == "stored"


def test_a_repeated_run_reads_the_same_versions_and_gives_the_same_result(
    client: TestClient, study: dict[str, Any], system: System
) -> None:
    created = client.post(f"/api/v1/runs/{study['id']}/reruns", headers=AUTHORISED)
    assert created.status_code == 202, created.text
    again = created.json()["id"]
    assert created.json()["parent_id"] == str(study["id"])
    path = f"/api/v1/runs/{again}/comparison"
    assert client.get(path).status_code == 409
    work(system, UUID(again))
    comparison = client.get(path).json()
    assert comparison["matches"] is True
    assert comparison["largest_difference"] == 0
    assert comparison["values_compared"] > 500
    assert system.catalogue.inputs(UUID(again)) == system.catalogue.inputs(study["id"])


def test_only_a_finished_study_can_be_shown_or_repeated(
    client: TestClient, study: dict[str, Any], panel_id: UUID, system: System
) -> None:
    assert client.get(f"/api/v1/runs/{panel_id}/report").status_code == 409
    assert client.get(f"/api/v1/runs/{study['id']}/comparison").status_code == 409
    assert client.get(f"/api/v1/runs/{uuid4()}/report").status_code == 404
    with pytest.raises(RunConflictError, match="not an analysis with a result"):
        system.analysis.repeat(panel_id)
    waiting = system.analysis.repeat(study["id"])
    assert client.get(f"/api/v1/runs/{waiting}/report").status_code == 409
    with pytest.raises(RunConflictError, match="not an analysis with a result"):
        system.analysis.repeat(waiting)


@pytest.mark.usefixtures("stations")
def test_later_data_does_not_change_what_a_waiting_study_reads(
    system: System, panel_id: UUID
) -> None:
    inputs = ChangeInputs.model_validate(STUDY | {"panel_id": str(panel_id)})
    waiting = system.analysis.submit(inputs)
    before = system.catalogue.inputs(waiting)
    system.panel.ingest(panel_id, ERA5, YEARS)
    work_all(system)
    assert system.catalogue.inputs(waiting) == before
    after = system.analysis.submit(inputs)
    roles = [role for role, _ in system.catalogue.inputs(after)]
    assert roles[:3] == ["model:00123", "model:00456", "model:00789"]
    finding = work(system, after)["result"]["findings"][0]
    # The other source never changes, so it does not show the warming.
    assert finding["agreement"]["stations"] == 3
    assert finding["sensitivity"]["changed_by"] == ["data source"]


def test_a_version_must_cover_the_period_and_belong_to_the_place(
    system: System, panel_id: UUID, engine: sa.Engine
) -> None:
    here = system.panel.result(panel_id).members[0].point
    away = Point(here.latitude + 1, here.longitude)
    name = system.panel.result(panel_id).members[0].location_id
    work(system, system.ingestion.submit(ERA5, RetrievalRequest(name, YEARS, away)))
    with engine.connect() as connection:
        assert runs.find_version(connection, ERA5, name, here, YEARS) is None
        assert runs.find_version(connection, ERA5, name, away, YEARS) is not None
    run = work(system, system.ingestion.submit(ERA5, RetrievalRequest(name, YEARS, here)))
    first = run["output_version_id"]
    longer = DatePeriod(YEARS.start, date(2021, 2, 1))
    with engine.connect() as connection:
        assert runs.find_version(connection, ERA5, name, here, YEARS) == first
        assert runs.find_version(connection, ERA5, name, here, longer) is None
        assert runs.find_version(connection, DWD, name, here, YEARS) is None


@pytest.mark.usefixtures("stations")
def test_the_unusual_months_can_be_asked_for_alone(system: System, panel_id: UUID) -> None:
    fields = {name: STUDY[name] for name in ("start", "end", "reference_start", "reference_end")}
    inputs = AnomalyInputs.model_validate(fields | {"panel_id": str(panel_id)})
    run = work(system, system.analysis.submit(inputs))
    assert run["status"] == "succeeded"
    assert run["result"]["months_examined"] == 2 * 3 * 72


def test_the_command_line_covers_every_analysis(
    system: System,
    panel_id: UUID,
    study: dict[str, Any],
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    bind_storage(system.engine, system.files)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TERRASCOPE_DATABASE_URL", database_url)
    monkeypatch.setenv("TERRASCOPE_STORAGE_DIR", str(system.files.root))

    def call(*command: str) -> str:
        result = CliRunner().invoke(app, command)
        assert result.exit_code == 0, result.output
        return result.output

    def analyse(*command: str) -> str:
        run_id = call(*command, "--no-wait").split()[1]
        work(system, UUID(run_id))
        return call("runs", "show", run_id)

    inputs = dict(system.catalogue.inputs(study["id"]))
    one, two = (str(inputs[f"station:{name}"]) for name in ("00123", "00456"))
    period = ("2015-01-01", "2021-01-01")
    rain = ("--variable", "precipitation_sum")
    assert "Interval" in analyse("statistics", one, "00123", *period)
    assert "with at least 1 mm" in analyse("statistics", one, "00123", *period, *rain)
    assert "Winter" in analyse("seasons", one, "00123", *period)
    assert "Change   +2.8" in analyse("trend", one, "00123", *period)
    short = analyse("trend", one, "00123", "2015-01-01", "2017-01-01")
    assert "No value only 24 months" in short
    related = analyse("correlate", one, "00123", two, "00456", *period, "--max-lag", "2")
    assert "Shift  2" in related
    assert "does not show what causes what" in related
    # Both need a reference that these six years do not cover.
    for command in ("study", "anomalies"):
        refused = CliRunner().invoke(app, [command, str(panel_id)])
        assert refused.exit_code == 1
        assert "have no dwd-daily-kl data" in refused.output

    shown = call("runs", "show", str(study["id"]))
    assert f"/api/v1/runs/{study['id']}/report" in shown
    assert "random panels: 20 of 20 agree" in shown
    assert "<h2>Limitations</h2>" in call("report", str(study["id"]))
    monkeypatch.setattr("terrascope.cli._follow", lambda system, run_id: work(system, run_id))
    assert "Same     yes" in call("rerun", str(study["id"]))


def test_changes_at_the_stations_are_counted() -> None:
    def summary(day: str, elevation: float) -> dict[str, Any]:
        place = {"latitude": 50.0, "longitude": 8.0, "last_day": None}
        return {
            "sources": [
                {
                    "regimes": [
                        {"variable": "x", "first_day": "1950-01-01", "method": "a"},
                        {"variable": "x", "first_day": day, "method": "b"},
                    ],
                    "location_history": [
                        place | {"first_day": "1950-01-01", "elevation_m": 100.0},
                        place | {"first_day": "2016-01-01", "elevation_m": elevation},
                    ],
                }
            ]
        }

    summaries = [summary("2017-01-01", 100.0), summary("1960-01-01", 150.0), {}]
    assert summarise_changes(["x", "y"], YEARS, summaries) == [
        "The provider changed how it determines x at 1 of 3 stations within the period.",
        "1 of 3 stations moved within the period.",
    ]


def test_missing_data_is_an_expected_error(system: System, panel_id: UUID) -> None:
    with pytest.raises(MissingDataError, match="3 of the 3 stations"):
        system.analysis.submit(AnomalyInputs(panel_id=panel_id))
