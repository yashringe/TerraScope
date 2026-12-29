"""The vegetation index through the real services: images, versions, calculations and origin."""

import json
import math
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import SecretStr

from terrascope.api.app import create_app
from terrascope.providers.http import HttpClient
from terrascope.providers.vegetation import HOST, SUOMI_NPP, VegetationProvider
from terrascope.providers.vegetation.grid import RADIUS_M, TILE_M, cover
from terrascope.reference import states
from terrascope.services.system import System, assemble
from terrascope.storage.files import FileStore
from tests.integration.test_mcp import call
from tests.integration.test_panel import AUTHORISED, KEY, work

PIXEL_M = TILE_M / SUOMI_NPP.pixels_per_tile

BODY = {
    "dataset_id": "viirs-ndvi-16day",
    "location_id": "DE-HB",
    "start": "2015-01-01",
    "end": "2021-01-01",
}


class SubsetService:
    """Bremen, which gets greener by 0.05 per decade. One January is hidden by clouds."""

    def __init__(self) -> None:
        self.window = cover(states()["DE-HB"], SUOMI_NPP.pixels_per_tile).window
        self.count = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.count += 1
        params = request.url.params
        first, last = (datetime.strptime(params[n], "A%Y%j") for n in ("startDate", "endDate"))
        size = self.window.rows * self.window.columns
        subset = [
            {
                "band": params["band"],
                "modis_date": f"{day:A%Y%j}",
                "data": [self.value(params["band"], day.date())] * size,
            }
            for day in (first + timedelta(days=8 * n) for n in range(10))
            if day <= last
        ]
        window = self.window
        document = {
            "nrows": window.rows,
            "ncols": window.columns,
            "xllcorner": f"{-math.pi * RADIUS_M + window.column * PIXEL_M:.2f}",
            "yllcorner": f"{math.pi * RADIUS_M / 2 - (window.row + window.rows) * PIXEL_M:.2f}",
            "subset": subset,
        }
        return httpx.Response(200, content=json.dumps(document).encode())

    def value(self, band: str, day: date) -> int:
        if band != SUOMI_NPP.ndvi:
            return 9 if (day.year, day.month) == (2018, 1) else 0
        years = (day - date(2015, 1, 1)).days / 365.25
        return round(6000 - 2000 * math.cos(2 * math.pi * (years - 0.05)) + 50 * years)


@pytest.fixture(autouse=True)
def without_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit per minute is tested with the other providers."""
    monkeypatch.setattr(VegetationProvider, "limits", lambda _: ())


@pytest.fixture
def service() -> SubsetService:
    return SubsetService()


@pytest.fixture
def system(engine: sa.Engine, files: FileStore, service: SubsetService) -> System:
    client = httpx.Client(transport=httpx.MockTransport(service))
    return assemble(engine, files, HttpClient(frozenset({HOST}), client=client))


@pytest.fixture
def client(system: System) -> Iterator[TestClient]:
    with TestClient(create_app(system, SecretStr(KEY))) as client:
        yield client


def run(system: System, client: TestClient, path: str, body: dict[str, Any]) -> dict[str, Any]:
    created = client.post(path, json=body, headers=AUTHORISED)
    assert created.status_code == 202, created.text
    finished = work(system, created.json()["id"])
    assert finished["status"] == "succeeded", finished["error"]
    return finished


def test_from_images_to_an_observed_change(
    system: System, client: TestClient, service: SubsetService
) -> None:
    finished = run(system, client, "/api/v1/ingestions", BODY)
    version_id = str(finished["output_version_id"])
    # One rectangle, two layers, five parts of each of six years.
    assert service.count == 60

    detail = client.get(f"/api/v1/dataset-versions/{version_id}").json()
    assert detail["row_count"] == 6 * 23 * 2
    report = client.get(f"/api/v1/dataset-versions/{version_id}/quality-report").json()
    index = next(v for v in report["variables"] if v["variable"] == "vegetation_index")
    assert (index["expected"], index["missing"], index["absent"]) == (138, 2, 0)
    assert index["duplicates"] == index["outside_period"] == 0
    assert index["longest_gap"]["start"].startswith("2018-01-01")
    provenance = client.get(f"/api/v1/dataset-versions/{version_id}/provenance").json()
    assert "DE-HB" in json.dumps(provenance)

    where = {"version_id": version_id, "location_id": "DE-HB", "variable": "vegetation_index"}
    period = {"start": "2015-01-01", "end": "2021-01-01"}
    trend = run(system, client, "/api/v1/runs", {"operation": "trend_analysis"} | where | period)[
        "result"
    ]
    assert trend["unit"] == "1"
    assert trend["per_decade"] == pytest.approx(0.05, abs=0.005)
    assert (trend["months_used"], trend["months_per_year"]) == (42, 7)
    assert "harvests" in trend["warnings"][0]
    seasons = run(system, client, "/api/v1/runs", {"operation": "seasonal_cycle"} | where | period)[
        "result"
    ]
    by_month = {item["name"]: item["mean"] for item in seasons["months"]}
    assert max(by_month, key=by_month.__getitem__) == "July"

    refused = client.post(
        "/api/v1/runs", json={"operation": "statistics"} | where | period, headers=AUTHORISED
    )
    assert refused.status_code == 422

    found = call(system, "find_stations", {"place": "Bremen"}).structured_content
    (state,) = found["states"]
    assert state["location_id"] == "DE-HB"
    assert state["data"][0]["version_id"] == version_id
    created = client.get("/api/v1/runs?limit=1").json()["items"][0]["id"]
    outcome = call(system, "get_run", {"run_id": created}).structured_content
    assert "0.6" in " ".join(outcome["summary"])
    assert "Didan" in outcome["sources"][0]


def test_images_are_downloaded_once(
    system: System, client: TestClient, service: SubsetService
) -> None:
    first = run(system, client, "/api/v1/ingestions", BODY)
    second = run(system, client, "/api/v1/ingestions", BODY | {"start": "2016-01-01"})
    assert first["output_version_id"] != second["output_version_id"]
    assert service.count == 60


def test_an_unknown_state_is_refused(client: TestClient) -> None:
    body = BODY | {"location_id": "DE-XX"}
    refused = client.post("/api/v1/ingestions", json=body, headers=AUTHORISED)
    assert refused.status_code == 422
    assert "DE-HE" in refused.json()["detail"]
