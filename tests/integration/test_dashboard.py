"""The dashboard on the real services."""
# The fixtures come from another file, and every test names them again.
# ruff: noqa: F811

from datetime import date
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from terrascope.analytics.change import TrendInputs
from terrascope.domain.periods import DatePeriod
from terrascope.services.system import System
from tests.integration.test_panel import DWD, ERA5, FakeServers, work, work_all
from tests.integration.test_study import (  # noqa: F401
    YEARS,
    client,
    panel_id,
    servers,
    stations,
    study,
    system,
)


def test_an_empty_installation_has_a_start_page(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert "Nothing is stored yet" in page.text


def test_the_start_page_leads_to_everything(
    client: TestClient,
    system: System,
    study: dict[str, Any],
    panel_id: UUID,
) -> None:
    system.analysis.repeat(study["id"])
    page = client.get("/")
    assert page.headers["content-security-policy"].startswith("default-src 'none'")
    assert "Temperature rose by 2.8" in page.text
    assert page.text.count(f'href="/api/v1/runs/{study["id"]}/report"') == 2
    assert f'href="/api/v1/panels/{panel_id}/report"' in page.text
    assert "3 of 3" in page.text
    assert ": 1 queued" in page.text
    places = system.dashboard.overview().places
    assert [(place.name, place.in_panel) for place in places] == [
        ("Test 0", True),
        ("Test 1", True),
        ("Test 2", True),
    ]
    assert places[0].latitude == pytest.approx(50.8113)
    for place in places:
        assert client.get(f"/data/{place.sources[0].version_id}").status_code == 200


def test_the_page_of_a_place_shows_its_data_changes_and_origin(
    client: TestClient,
    system: System,
    stations: None,  # noqa: ARG001
) -> None:
    place = system.dashboard.overview().places[0]
    version = place.sources[0].version_id
    inputs = TrendInputs(
        version_id=version,
        location_id=place.location_id,
        variable="air_temperature_mean",
        start=YEARS.start,
        end=YEARS.end,
    )
    first = system.analysis.submit(inputs)
    work(system, first)
    work(system, system.analysis.submit(inputs))
    work(system, system.analysis.repeat(first))
    other = inputs.model_copy(update={"seed": 2})
    work(system, system.analysis.submit(other))

    data = system.dashboard.place(version)
    assert len(data.trends) == 2, "the same request is shown once"
    assert [year for year, _ in data.series[0].years] == list(range(2015, 2021))
    assert (data.source.first, data.source.last) == (date(2015, 1, 1), date(2020, 12, 31))
    page = client.get(f"/data/{version}").text
    assert "Changes calculated from these data" in page
    assert "Deutscher Wetterdienst" in page
    assert "https://opendata.dwd.de/" in page
    neighbour = system.dashboard.overview().places[1].sources[0].version_id
    assert system.dashboard.place(neighbour).trends == []


def test_the_longest_version_represents_a_place(
    client: TestClient,
    system: System,
    panel_id: UUID,
    stations: None,  # noqa: ARG001
) -> None:
    longest = {p.location_id: p.sources[0].version_id for p in system.dashboard.overview().places}
    system.panel.ingest(panel_id, DWD, DatePeriod(date(2019, 1, 1), date(2020, 1, 1)))
    system.panel.ingest(panel_id, ERA5, DatePeriod(date(2020, 1, 1), date(2020, 3, 1)))
    work_all(system)
    places = system.dashboard.overview().places
    assert {p.location_id: p.sources[0].version_id for p in places} == longest
    assert [source.dataset_id for source in places[0].sources] == [DWD, ERA5]
    page = client.get(f"/data/{places[0].sources[1].version_id}").text
    assert "Hours are combined to days in UTC" in page
    assert f'href="/data/{places[0].sources[0].version_id}"' in page


def test_the_dashboard_only_reads_and_shows_no_conversation(
    client: TestClient,
    system: System,
    servers: FakeServers,
) -> None:
    system.assistant.ask("Is my secret garden in Marburg warmer?")
    work_all(system)
    before = system.catalogue.runs(100).items
    requests = len(servers.requests)
    page = client.get("/").text
    assert "garden" not in page
    assert client.post("/").status_code == 405
    assert system.catalogue.runs(100).items == before
    assert len(servers.requests) == requests


def test_an_unknown_version_is_not_found(client: TestClient) -> None:
    assert client.get(f"/data/{uuid4()}").status_code == 404
    assert client.get("/data/x").status_code == 422
