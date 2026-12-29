"""Provider for the vegetation index, through the subset service of ORNL DAAC."""

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from functools import cached_property
from itertools import groupby

import httpx

from terrascope.domain.errors import ParseError, PermanentProviderError
from terrascope.domain.geography import Region
from terrascope.domain.observations import OBSERVATION_SCHEMA
from terrascope.domain.periods import DatePeriod, composites_of
from terrascope.domain.variables import VEGETATION_INDEX, VEGETATION_INDEX_AREA
from terrascope.providers.base import (
    Chunk,
    DatasetDescription,
    Limit,
    MeasurementRegime,
    MergeResult,
    Origin,
    ParsedData,
    RawObject,
    Reading,
    RetrievalRequest,
)
from terrascope.providers.http import HttpClient
from terrascope.providers.vegetation.grid import Mask, Window, cover
from terrascope.providers.vegetation.parser import (
    MIN_AREA,
    Composite,
    Tile,
    average_region,
    parse_answer,
    summarise_ranks,
    to_table,
)
from terrascope.providers.vegetation.products import Product

HOST = "modis.ornl.gov"
MAX_REACH_KM = 100
COMPOSITES_PER_CALL = 5
"""The service returns at most ten dates. For VIIRS, it has a composite every 8 days, although each
covers 16. Then only every second one is used, so that nothing counts twice."""


class VegetationProvider:
    """Averages the vegetation index over a German state.

    Args:
        product: Which satellite to use.
        http: Client that is allowed to contact ``HOST``. The caller owns and closes it.
        regions: The areas that can be retrieved, by their ID.
        now: Replaceable for tests.
    """

    def __init__(
        self,
        product: Product,
        http: HttpClient,
        regions: Callable[[], Mapping[str, Region]],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._product = product
        self._http = http
        self._read_regions = regions
        self._now = now
        self._masks: dict[str, Mask] = {}

    def describe(self) -> DatasetDescription:
        """Return dataset metadata without any network access."""
        return DatasetDescription(
            dataset_id=self._product.dataset_id,
            title=self._product.title,
            provider="NASA LP DAAC, through the subset service of ORNL DAAC",
            origin=Origin.SATELLITE,
            variables=(VEGETATION_INDEX.name, VEGETATION_INDEX_AREA.name),
            licence="Free to use, citation requested",
            attribution=(
                f"{self._product.citation}. Retrieved through ORNL DAAC. State borders: Natural"
                " Earth. Data processed"
            ),
            documentation_url=self._product.documentation_url,
        )

    def limits(self) -> Sequence[Limit]:
        """Return a self-chosen limit, because the service publishes none."""
        return (Limit(60, 30.0),)

    def check(self, request: RetrievalRequest) -> None:
        """Reject unknown regions and periods without images."""
        if request.location_id not in self._regions:
            known = ", ".join(sorted(self._regions))
            raise PermanentProviderError(f"unknown region, expected one of {known}")
        first, last = self._product.first_day, self._product.last_day
        if request.period.start < first or request.period.end > last:
            raise PermanentProviderError(f"there are images from {first} to {last} only")
        if not self._composites(request.period):
            raise PermanentProviderError("the period contains no complete span of 16 days")

    def plan(self, request: RetrievalRequest) -> Sequence[Chunk]:
        """Split a region into rectangles and the period into parts of a year."""
        self.check(request)
        longest = 2 * MAX_REACH_KM * self._product.pixels_per_km - 2
        windows = self._mask(request.location_id).window.split(longest)
        composites = self._composites(request.period)
        # Always the same groups, so that a longer period finds the files of a shorter one.
        starts: dict[tuple[int, int], list[date]] = {}
        for composite in composites:
            number = (composite.start.timetuple().tm_yday - self._product.first_composite) // _DAYS
            key = (composite.start.year, number // COMPOSITES_PER_CALL)
            starts.setdefault(key, []).append(composite.start)
        return [
            self._chunk(request.location_id, window, position, layer, year, group)
            for year, group in starts
            for position, window in enumerate(windows, start=1)
            for layer in (self._product.ndvi, self._product.reliability)
        ]

    def fetch(self, chunk: Chunk) -> RawObject:
        """Download one layer of one rectangle."""
        return RawObject(chunk, self._http.get(chunk.url), self._now())

    def read(self, raw: Iterable[RawObject], period: DatePeriod) -> Reading:
        """Combine all images to one value per composite."""
        expected = self._composites(period)
        starts = {composite.start for composite in expected}
        regime = MeasurementRegime(
            VEGETATION_INDEX.name, self._product.first_day, None, self._product.method
        )
        found: dict[date, Composite] = {}
        parts: list[ParsedData] = []
        region_id = ""
        # A few dates at a time, because all images of a large state would fill the memory.
        for _, files in groupby(raw, key=lambda item: _parameter(item, "startDate")):
            tiles: dict[date, list[Tile]] = {}
            for file in files:
                region_id = file.chunk.location_id
                parts.append(ParsedData(OBSERVATION_SCHEMA.empty_table(), (regime,), (), {}))
                for tile in parse_answer(file.content, self._product, _parameter(file, "band")):
                    if tile.day in starts:
                        tiles.setdefault(tile.day, []).append(tile)
            for day, images in tiles.items():
                composite = average_region(images, self._mask(region_id), self._product)
                if composite is not None:
                    found[day] = composite
        if not found:
            raise ParseError("there are no images for this period")
        mask = self._mask(region_id)
        ranks = summarise_ranks(list(found.values()), self._product)
        return Reading(
            parts=parts,
            merged=MergeResult(to_table(found, region_id, expected), 0, 0),
            details={
                "border": self._regions[region_id].source,
                "area_km2": round(mask.area_km2, 1),
                "pixels": int((mask.shares > 0).sum()),
                "pixel_km2": round(mask.window.side_m**2 / 1e6, 6),
                "usable_ranks": list(self._product.usable),
                "least_usable_area": MIN_AREA,
                "area_by_rank": {name: round(share, 5) for name, share in ranks.items()},
            },
        )

    def _composites(self, period: DatePeriod) -> list[DatePeriod]:
        return composites_of(period, _DAYS, self._product.first_composite)

    @cached_property
    def _regions(self) -> Mapping[str, Region]:
        return self._read_regions()

    def _mask(self, region_id: str) -> Mask:
        if region_id not in self._masks:
            self._masks[region_id] = cover(self._regions[region_id], self._product.pixels_per_tile)
        return self._masks[region_id]

    def _chunk(
        self, region_id: str, window: Window, position: int, layer: str, year: int, group: int
    ) -> Chunk:
        centre = window.centre()
        first = group * COMPOSITES_PER_CALL * _DAYS + self._product.first_composite
        last = min(first + COMPOSITES_PER_CALL * _DAYS - 1, 365)
        query = httpx.QueryParams(
            {
                "latitude": f"{centre.latitude:.5f}",
                "longitude": f"{centre.longitude:.5f}",
                "band": layer,
                "startDate": f"A{year}{first:03}",
                "endDate": f"A{year}{last:03}",
                "kmAboveBelow": self._reach(window.rows),
                "kmLeftRight": self._reach(window.columns),
            }
        )
        kind = "index" if layer == self._product.ndvi else "quality"
        return Chunk(
            location_id=region_id,
            url=f"https://{HOST}/rst/api/v1/{self._product.name}/subset?{query}",
            role=f"{kind} {year}-{group + 1} part {position}",
            estimated_bytes=window.rows * window.columns * 2 * COMPOSITES_PER_CALL * 5,
            is_final=True,
        )

    def _reach(self, pixels: int) -> int:
        """Return the kilometres to each side of the middle, with one pixel to spare."""
        return math.ceil((pixels / 2 + 1) / self._product.pixels_per_km)


_DAYS = VEGETATION_INDEX.composite_days or 0


def _parameter(raw: RawObject, name: str) -> str:
    return httpx.URL(raw.chunk.url).params[name]
