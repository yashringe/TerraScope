"""From satellite pixels to one value for a region, checked against grids small enough for paper."""

import json
import math
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import numpy as np
import pytest

from terrascope.domain.errors import ParseError, PermanentProviderError
from terrascope.domain.geography import STATE_AREAS_KM2, Region
from terrascope.domain.periods import DatePeriod, composites_of
from terrascope.providers.base import RawObject, Reading, RetrievalRequest
from terrascope.providers.http import HttpClient
from terrascope.providers.vegetation import AQUA, HOST, SUOMI_NPP, VegetationProvider
from terrascope.providers.vegetation.grid import RADIUS_M, TILE_M, Window, cover, locate
from terrascope.providers.vegetation.products import Product
from terrascope.reference import states
from tests.conftest import SAMPLES as DWD_SAMPLES

SAMPLES = DWD_SAMPLES.parent

PIXEL_M = TILE_M / SUOMI_NPP.pixels_per_tile
NDVI, RELIABILITY = SUOMI_NPP.ndvi, SUOMI_NPP.reliability

ROW, COLUMN = 9202, 44397
WEST = -math.pi * RADIUS_M + COLUMN * PIXEL_M
NORTH = math.pi * RADIUS_M / 2 - ROW * PIXEL_M
FIRST = DatePeriod(date(2015, 1, 1), date(2015, 1, 17))


def corner(column: float, row: float) -> tuple[float, float]:
    """Return longitude and latitude of a position on the small grid."""
    latitude = (NORTH - row * PIXEL_M) / RADIUS_M
    longitude = (WEST + column * PIXEL_M) / RADIUS_M / math.cos(latitude)
    return math.degrees(longitude), math.degrees(latitude)


def region(*corners: tuple[float, float], hole: Sequence[tuple[float, float]] = ()) -> Region:
    rings = [tuple(corner(*c) for c in (*ring, ring[0])) for ring in (corners, hole) if ring]
    return Region("DE-XX", "Test", (tuple(rings),), "drawn by hand")


SMALL = region((0, 0), (2.5, 0), (2.5, 2), (0, 2))
"""Two rows. Of three columns, the last one belongs to the region with one half."""


def answer(layer: str, days: dict[date, list[list[int]]], row: int = 0, column: int = 0) -> bytes:
    grid = next(iter(days.values()))
    subset = [
        {"band": layer, "modis_date": f"{day:A%Y%j}", "data": [v for line in grid for v in line]}
        for day, grid in days.items()
    ]
    document = {
        "nrows": len(grid),
        "ncols": len(grid[0]),
        "xllcorner": f"{WEST + column * PIXEL_M:.2f}",
        "yllcorner": f"{NORTH - (row + len(grid)) * PIXEL_M:.2f}",
        "subset": subset,
    }
    return json.dumps(document).encode()


type Read = Callable[..., Reading]


@pytest.fixture
def read() -> Read:
    def read(
        ndvi: bytes,
        rank: bytes,
        where: Region = SMALL,
        period: DatePeriod = FIRST,
        product: Product = SUOMI_NPP,
    ) -> Reading:
        provider = VegetationProvider(product, HttpClient(frozenset()), lambda: {"DE-XX": where})
        chunks = provider.plan(RetrievalRequest("DE-XX", period))[:2]
        now = datetime(2026, 12, 28, tzinfo=UTC)
        pairs = zip(chunks, (ndvi, rank), strict=True)
        return provider.read([RawObject(chunk, content, now) for chunk, content in pairs], period)

    return read


def values(reading: Reading) -> dict[str, list[tuple[float | None, str]]]:
    found: dict[str, list[tuple[float | None, str]]] = {}
    for row in reading.merged.observations.to_pylist():
        found.setdefault(row["variable"], []).append((row["value"], row["quality"]))
    return found


def test_the_mean_is_the_one_calculated_by_hand(read: Read) -> None:
    ndvi = answer(NDVI, {FIRST.start: [[8000, 6000, 1000], [4000, 9999, 2000]]})
    rank = answer(RELIABILITY, {FIRST.start: [[0, 1, 2], [3, 9, 0]]})
    reading = read(ndvi, rank)
    # Cloud hides one whole pixel. The last column counts one half:
    # (0.8 + 0.6 + 0.4 + 0.1 / 2 + 0.2 / 2) / (1 + 1 + 1 + 1/2 + 1/2) = 1.95 / 4
    ((mean, quality),) = values(reading)["vegetation_index"]
    assert mean == pytest.approx(0.4875, abs=1e-6)
    assert quality == "ok"
    ((share, _),) = values(reading)["vegetation_index_area"]
    assert share == pytest.approx(4 / 5, abs=1e-6)
    assert reading.details["area_by_rank"]["cloud"] == pytest.approx(1 / 5, abs=1e-5)
    assert reading.details["area_km2"] == pytest.approx(5 * PIXEL_M**2 / 1e6, abs=0.1)


@pytest.mark.parametrize(
    ("rank", "value", "quality"),
    [
        ([[9, 9, 9], [0, 9, 9]], 0.4, "rejected"),
        ([[9, 7, 8], [10, 11, -1]], None, "missing"),
        ([[4, 5, 6], [6, 5, 4]], None, "missing"),
        ([[-4, -4, -4], [0, -4, -4]], 0.4, "ok"),
        ([[-4, -4, -4], [-4, -4, -4]], None, "missing"),
    ],
)
def test_too_few_usable_pixels_are_marked_and_not_hidden(
    read: Read, rank: list[list[int]], value: float | None, quality: str
) -> None:
    ndvi = answer(NDVI, {FIRST.start: [[8000, 6000, 1000], [4000, 9999, 2000]]})
    reading = read(ndvi, answer(RELIABILITY, {FIRST.start: rank}))
    ((found, mark),) = values(reading)["vegetation_index"]
    assert found == (None if value is None else pytest.approx(value))
    assert mark == quality


def test_a_fill_value_is_never_averaged(read: Read) -> None:
    ndvi = answer(NDVI, {FIRST.start: [[-15000, 6000, 1000], [4000, 5000, 2000]]})
    good = answer(RELIABILITY, {FIRST.start: [[0, 0, 0], [0, 0, 0]]})
    ((mean, _),) = values(read(ndvi, good))["vegetation_index"]
    assert mean == pytest.approx((0.6 + 0.4 + 0.5 + 0.05 + 0.1) / 4, abs=1e-6)


def test_an_absent_composite_is_missing(read: Read) -> None:
    period = DatePeriod(date(2015, 1, 1), date(2015, 2, 2))
    grid = [[5000] * 3] * 2
    between = FIRST.start + timedelta(days=8)
    ndvi = answer(NDVI, {FIRST.start: grid, between: [[1] * 3] * 2})
    rank = answer(RELIABILITY, {FIRST.start: [[0] * 3] * 2, between: [[0] * 3] * 2})
    found = values(read(ndvi, rank, period=period))["vegetation_index"]
    # The image that starts in between shares its days with both, so it is not used.
    assert found == [(pytest.approx(0.5), "ok"), (None, "missing")]


@pytest.mark.parametrize(
    ("ndvi", "rank", "message"),
    [
        (b"<html>", None, "unreadable"),
        (b'{"nrows": 2}', None, "unreadable"),
        (answer(NDVI, {FIRST.start: [[1, 2], [3, 4]]}), None, "absent"),
        (answer(NDVI, {FIRST.start: [[1] * 3] * 2}, column=100), None, "absent"),
        (answer(RELIABILITY, {FIRST.start: [[1] * 3] * 2}), None, "layer"),
        (None, answer(RELIABILITY, {FIRST.start: [[12] * 3] * 2}), "unknown quality"),
        (None, answer(RELIABILITY, {date(2015, 1, 9): [[0] * 3] * 2}), "no images"),
    ],
)
def test_an_unexpected_answer_is_an_error(
    read: Read, ndvi: bytes | None, rank: bytes | None, message: str
) -> None:
    good = [[0] * 3] * 2
    with pytest.raises(ParseError, match=message):
        read(
            ndvi or answer(NDVI, {FIRST.start: good}),
            rank or answer(RELIABILITY, {FIRST.start: good}),
        )


def test_pixels_beside_the_grid_are_an_error(read: Read) -> None:
    document = json.loads(answer(NDVI, {FIRST.start: [[1] * 3] * 2}))
    document["xllcorner"] = f"{WEST + 0.3 * PIXEL_M:.2f}"
    with pytest.raises(ParseError, match="do not fit the grid"):
        read(json.dumps(document).encode(), b"")


def test_a_border_cuts_pixels_exactly() -> None:
    triangle = cover(region((0, 0), (2, 0), (0, 2)), 2400)
    assert triangle.shares == pytest.approx(np.array([[1, 0.5], [0.5, 0]]), abs=1e-6)
    hole = [(1, 1), (2, 1), (2, 2), (1, 2)]
    ring = cover(region((0, 0), (3, 0), (3, 3), (0, 3), hole=hole), 2400)
    assert ring.shares.sum() == pytest.approx(8, abs=1e-6)
    assert ring.shares[1, 1] == pytest.approx(0, abs=1e-6)


def test_the_states_have_about_their_official_area() -> None:
    for code in ("DE-HE", "DE-BE", "DE-SL"):
        state = states()[code]
        assert cover(state, 2400).area_km2 == pytest.approx(STATE_AREAS_KM2[state.name], rel=0.03)
    assert {state.name for state in states().values()} == set(STATE_AREAS_KM2)


def test_the_parts_of_a_window_cover_it_once() -> None:
    whole = Window(10, 20, 543, 345, PIXEL_M)
    seen = np.zeros((543, 345), dtype=int)
    for part in whole.split(200):
        assert max(part.rows, part.columns) <= 200
        seen[part.within(whole)] += 1
    assert (seen == 1).all()
    west = -math.pi * RADIUS_M + 20 * PIXEL_M
    south = math.pi * RADIUS_M / 2 - (10 + 543) * PIXEL_M
    assert locate(west, south, 543, 345, PIXEL_M) == whole


def test_the_composites_of_a_year() -> None:
    year = composites_of(DatePeriod(date(2016, 1, 1), date(2017, 1, 1)), 16)
    assert len(year) == 23
    assert sum(item.days for item in year) == 366
    assert year[-1] == DatePeriod(date(2016, 12, 18), date(2017, 1, 1))
    assert len(composites_of(DatePeriod(date(2016, 1, 2), date(2016, 2, 1)), 16)) == 0
    # Aqua starts on 9 January, and its last composite reaches into the next year.
    aqua = composites_of(DatePeriod(date(2015, 1, 1), date(2017, 1, 1)), 16, 9)
    assert len(aqua) == 45
    assert aqua[22] == DatePeriod(date(2015, 12, 27), date(2016, 1, 9))
    assert aqua[-1].end == date(2016, 12, 26)


def make_provider(
    respond: Callable[[httpx.Request], httpx.Response], product: Product = SUOMI_NPP
) -> VegetationProvider:
    client = httpx.Client(transport=httpx.MockTransport(respond))
    return VegetationProvider(product, HttpClient(frozenset({HOST}), client=client), states)


@pytest.mark.parametrize("product", [AQUA, SUOMI_NPP])
def test_a_plan_stays_within_the_limits_of_the_service(product: Product) -> None:
    provider = make_provider(lambda _: httpx.Response(200, content=b"x"), product)
    period = DatePeriod(date(2013, 1, 1), date(2024, 1, 1))
    chunks = provider.plan(RetrievalRequest("DE-HE", period))
    assert len(chunks) == len({chunk.url for chunk in chunks}) == 11 * 5 * 2 * 2
    for chunk in chunks:
        params: Any = httpx.URL(chunk.url).params
        assert 0 < int(params["kmAboveBelow"]) <= 100
        assert 0 < int(params["kmLeftRight"]) <= 100
        assert int(params["endDate"][5:]) - int(params["startDate"][5:]) < 80
    # A shorter period uses the same files, so nothing is downloaded twice.
    shorter = provider.plan(
        RetrievalRequest("DE-HE", DatePeriod(date(2020, 1, 17), date(2020, 6, 1)))
    )
    assert {chunk.url for chunk in shorter} < {chunk.url for chunk in chunks}
    assert provider.fetch(chunks[0]).content == b"x"


@pytest.mark.parametrize(
    ("name", "start", "end"),
    [
        ("03164", date(2015, 1, 1), date(2016, 1, 1)),
        ("DE-HE", date(2012, 1, 1), date(2016, 1, 1)),
        ("DE-HE", date(2015, 1, 1), date(2025, 1, 1)),
        ("DE-HE", date(2015, 1, 2), date(2015, 1, 9)),
    ],
)
def test_impossible_requests_are_refused(name: str, start: date, end: date) -> None:
    provider = make_provider(lambda _: httpx.Response(500))
    with pytest.raises(PermanentProviderError):
        provider.check(RetrievalRequest(name, DatePeriod(start, end)))


@pytest.mark.parametrize(
    ("product", "sample", "start", "marks"),
    [
        (SUOMI_NPP, "viirs", date(2020, 6, 9), ["ok", "rejected", "ok", "ok", "ok"]),
        (AQUA, "aqua", date(2020, 6, 17), ["ok"] * 5),
    ],
)
def test_a_real_answer_gives_the_mean_of_its_pixels(
    read: Read, product: Product, sample: str, start: date, marks: list[str]
) -> None:
    ndvi, rank = (
        (SAMPLES / "vegetation" / f"{sample}_2020_{layer}.json").read_bytes()
        for layer in ("NDVI", "pixel_reliability")
    )
    index, quality = (
        {image["modis_date"]: image["data"] for image in json.loads(content)["subset"]}
        for content in (ndvi, rank)
    )
    document, side = json.loads(ndvi), TILE_M / product.pixels_per_tile
    size = document["ncols"]
    # The service gives the corner in whole centimetres, so the exact one is the nearest pixel.
    left = round((float(document["xllcorner"]) - WEST) / side) + 1
    top = round((NORTH - float(document["yllcorner"])) / side) - size + 1
    # Nine whole pixels inside. The positions of the test grid count in pixels of VIIRS.
    box = [(left, top), (left + 3, top), (left + 3, top + 3), (left, top + 3)]
    inner = region(*((x * side / PIXEL_M, y * side / PIXEL_M) for x, y in box))
    period = DatePeriod(start, start + timedelta(days=80))
    found = values(read(ndvi, rank, inner, period, product))["vegetation_index"]
    pixels = [size * row + column for row in (1, 2, 3) for column in (1, 2, 3)]
    # VIIRS has an image every 8 days, and only every second one is used.
    for number, (value, mark) in enumerate(found):
        day = f"{start + timedelta(days=16 * number):A%Y%j}"
        good = [index[day][p] for p in pixels if quality[day][p] in product.usable]
        if good:
            assert value == pytest.approx(sum(good) / len(good) / 10_000, abs=1e-6)
        else:
            assert value is None
        assert mark == ("missing" if not good else "ok" if len(good) >= 4.5 else "rejected")
    assert [mark for _, mark in found] == marks
