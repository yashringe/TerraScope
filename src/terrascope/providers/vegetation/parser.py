"""From the pixels of satellite images to one value for a region."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time

import numpy as np
import pandas as pd
import pyarrow as pa

from terrascope.domain.errors import ParseError
from terrascope.domain.observations import Quality, to_observation_table
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import VEGETATION_INDEX, VEGETATION_INDEX_AREA
from terrascope.providers.vegetation.grid import TILE_M, Mask, Window, locate
from terrascope.providers.vegetation.products import WATER, Product

SCALE = 0.0001
_LOWEST, _HIGHEST = -10_000, 10_000
_ABSENT = -32_768

MIN_AREA = 0.50
"""Share of the region that must have usable pixels. Less could describe only the sunny part."""


@dataclass(frozen=True, slots=True)
class Tile:
    """One layer of one date in one rectangle."""

    layer: str
    day: date
    window: Window
    values: np.ndarray


@dataclass(frozen=True, slots=True)
class Composite:
    """What the images of one date say about a region."""

    value: float | None
    share: float
    """Part of the land that the value is based on."""

    area_by_rank: dict[int, float]
    """Part of the region with each judgement of NASA."""


def parse_answer(content: bytes, product: Product, layer: str) -> list[Tile]:
    """Read the tiles of one answer.

    Raises:
        ParseError: If the format or the position of the pixels is not as expected.
    """
    side = TILE_M / product.pixels_per_tile
    try:
        answer = json.loads(content)
        rows, columns = int(answer["nrows"]), int(answer["ncols"])
        window = locate(float(answer["xllcorner"]), float(answer["yllcorner"]), rows, columns, side)
        tiles = [
            Tile(
                item["band"],
                datetime.strptime(item["modis_date"], "A%Y%j").replace(tzinfo=UTC).date(),
                window,
                np.asarray(item["data"], dtype="int32").reshape(rows, columns),
            )
            for item in answer["subset"]
        ]
    except (ValueError, KeyError, TypeError, OverflowError) as error:
        raise ParseError(f"unreadable answer from the subset service: {error!r}") from error
    if not tiles or any(tile.layer != layer for tile in tiles):
        raise ParseError(f"the answer does not contain the layer {layer}")
    return tiles


def average_region(tiles: Sequence[Tile], mask: Mask, product: Product) -> Composite | None:
    """Average the usable pixels of one date by the area that lies in the region.

    Returns None if one of the two layers has no image.

    Raises:
        ParseError: If the images do not cover the region, or contradict each other.
    """
    layers = [
        [tile for tile in tiles if tile.layer == layer]
        for layer in (product.ndvi, product.reliability)
    ]
    if not all(layers):
        return None
    ndvi, rank = (_assemble(parts, mask) for parts in layers)
    areas = {int(code): float(mask.shares[rank == code].sum()) for code in np.unique(rank)}
    areas = {code: area for code, area in areas.items() if area > 0}
    if unknown := areas.keys() - product.ranks.keys():
        raise ParseError(f"unknown quality of pixels: {sorted(unknown)}")
    total = float(mask.shares.sum())
    land = total - areas.get(WATER, 0.0)
    usable = np.isin(rank, product.usable) & (ndvi >= _LOWEST) & (ndvi <= _HIGHEST)
    weights = mask.shares * usable
    used = float(weights.sum())
    return Composite(
        value=float((weights * ndvi).sum()) / used * SCALE if used > 0 else None,
        share=min(1.0, used / land) if land > 0 else 0.0,
        area_by_rank={code: area / total for code, area in areas.items()},
    )


def to_table(
    composites: Mapping[date, Composite], region_id: str, expected: Sequence[DatePeriod]
) -> pa.Table:
    """Write one value for every expected composite.

    One without images is a missing value. One with too few usable pixels keeps its value and is
    rejected, so the calculations leave it out and the quality report shows it.
    """
    rows: list[tuple[str, DatePeriod, float | None, Quality]] = []
    for period in expected:
        found = composites.get(period.start)
        value, share = (None, 0.0) if found is None else (found.value, found.share)
        quality = Quality.OK if share >= MIN_AREA else Quality.REJECTED
        if value is None:
            quality = Quality.MISSING
        rows.append((VEGETATION_INDEX.name, period, value, quality))
        rows.append((VEGETATION_INDEX_AREA.name, period, share, Quality.OK))
    frame = pd.DataFrame(
        {
            "location_id": region_id,
            "variable": [name for name, *_ in rows],
            "interval_start": _utc([period.start for _, period, *_ in rows]),
            "interval_end": _utc([period.end for _, period, *_ in rows]),
            "value": pd.Series([value for *_, value, _ in rows], dtype="float64"),
            "quality": [quality.value for *_, quality in rows],
            "source_flag": None,
        }
    )
    return to_observation_table(frame)


def summarise_ranks(composites: Sequence[Composite], product: Product) -> dict[str, float]:
    """Return which part of the region had which judgement, on average over all dates."""
    return {
        name: share
        for code, name in product.ranks.items()
        if (share := sum(c.area_by_rank.get(code, 0.0) for c in composites) / len(composites)) > 0
    }


def _assemble(tiles: Sequence[Tile], mask: Mask) -> np.ndarray:
    """Put the rectangles of one layer and date together."""
    whole = np.full(mask.shares.shape, _ABSENT, dtype="int32")
    for tile in tiles:
        common = tile.window.overlap(mask.window)
        if common is None:
            continue
        target = whole[common.within(mask.window)]
        new = tile.values[common.within(tile.window)]
        if ((target != _ABSENT) & (target != new)).any():
            raise ParseError(f"two images of {tile.day} contradict each other")
        target[:] = new
    if (absent := int(((whole == _ABSENT) & (mask.shares > 0)).sum())) > 0:
        raise ParseError(f"{absent} pixels of the region are absent on {tiles[0].day}")
    return whole


def _utc(days: Sequence[date]) -> "pd.Series[pd.Timestamp]":
    moments = [datetime.combine(day, time(), UTC) for day in days]
    return pd.Series(moments).astype("datetime64[us, UTC]")
