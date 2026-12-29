"""Provider for hourly reanalysis values at a point."""

import re
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, date, datetime, timedelta

import httpx
import pyarrow as pa

from terrascope.domain.errors import (
    PermanentProviderError,
    ProviderPausedError,
    SchemaError,
    TransientProviderError,
)
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE, PRECIPITATION_SUM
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
    read_separately,
)
from terrascope.providers.http import HttpClient
from terrascope.providers.openmeteo.parser import parse_answer

HOST = "archive-api.open-meteo.com"
EARLIEST_SUPPORTED = date(1950, 1, 1)

DAYS_PER_CALL = 14
"""Open-Meteo counts a request for more than two weeks as several calls."""

FINAL_AFTER_DAYS = 120
"""ECMWF replaces the first version of ERA5 after two to three months."""

_LOCATION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

_METHODS = {
    AIR_TEMPERATURE.name: "ERA5-Land, grid of 0.1°, mean elevation of the grid cell",
    PRECIPITATION_SUM.name: "ERA5, grid of 0.25°",
}


class OpenMeteoProvider:
    """Retrieves ERA5-Land temperature and ERA5 rainfall for one point at a time.

    Args:
        http: Client that is allowed to contact ``HOST``. The caller owns and closes it.
        now: Replaceable for tests.
    """

    def __init__(
        self, http: HttpClient, now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._http = http
        self._now = now

    def describe(self) -> DatasetDescription:
        """Return dataset metadata without any network access."""
        return DatasetDescription(
            dataset_id="era5-hourly",
            title="Hourly ERA5-Land temperature and ERA5 precipitation",
            provider="ECMWF Copernicus Climate Change Service, through Open-Meteo",
            origin=Origin.REANALYSIS,
            variables=(AIR_TEMPERATURE.name, PRECIPITATION_SUM.name),
            licence="CC BY 4.0",
            attribution=(
                "Weather data by Open-Meteo.com, CC BY 4.0. Contains modified Copernicus Climate"
                " Change Service information. Data processed"
            ),
            documentation_url="https://open-meteo.com/en/docs/historical-weather-api",
        )

    def limits(self) -> Sequence[Limit]:
        """Return 90% of the published limits, because others may share the network address."""
        return (Limit(60, 540.0), Limit(3600, 4_500.0), Limit(86_400, 9_000.0))

    def check(self, request: RetrievalRequest) -> None:
        """Reject requests without a position or outside the time that ERA5-Land covers."""
        if not _LOCATION_ID.fullmatch(request.location_id):
            raise PermanentProviderError("a location ID has 1 to 64 letters, digits, - or _")
        if request.point is None:
            raise PermanentProviderError("this dataset needs a latitude and a longitude")
        if request.period.start < EARLIEST_SUPPORTED:
            raise PermanentProviderError(f"there are no data before {EARLIEST_SUPPORTED}")
        if request.period.end > self._now().date():
            raise PermanentProviderError("the period must end in the past")

    def plan(self, request: RetrievalRequest) -> Sequence[Chunk]:
        """Split the period into calendar years, so that little is lost by an interruption."""
        self.check(request)
        period, chunks = request.period, []
        for year in range(period.start.year, period.end.year + 1):
            first = max(period.start, date(year, 1, 1))
            # The last rainfall sum ends at midnight, which the source counts as the next day.
            last = min(period.end, date(year, 12, 31))
            if first <= last:
                chunks.append(self._chunk(request, first, last))
        return chunks

    def fetch(self, chunk: Chunk) -> RawObject:
        """Download one year.

        Raises:
            ProviderPausedError: If Open-Meteo says that its hourly or daily limit is used up.
        """
        try:
            content = self._http.get(chunk.url)
        except TransientProviderError as error:
            if error.status == httpx.codes.TOO_MANY_REQUESTS:
                self._pause(error)
            raise
        return RawObject(chunk=chunk, content=content, retrieved_at=self._now())

    def read(self, raw: Iterable[RawObject], period: DatePeriod) -> Reading:
        """Convert the files to canonical observations."""
        return read_separately(self, raw, period)

    def parse(self, raw: RawObject, period: DatePeriod) -> ParsedData:
        """Convert one answer to canonical observations."""
        return ParsedData(
            observations=parse_answer(raw.content, raw.chunk.location_id, period),
            regimes=tuple(
                MeasurementRegime(variable, EARLIEST_SUPPORTED, None, method)
                for variable, method in _METHODS.items()
            ),
            location_history=(),
            unmeasured_rows={},
        )

    def combine(self, tables: Sequence[pa.Table]) -> MergeResult:
        """Join the years. No hour is in two of them."""
        table = pa.concat_tables(tables)
        if table.num_rows == 0:
            raise SchemaError("the answers contain no observations")
        return MergeResult(table, replaced_rows=0, changed_values=0)

    def _chunk(self, request: RetrievalRequest, first: date, last: date) -> Chunk:
        assert request.point is not None  # noqa: S101
        query = httpx.QueryParams(
            {
                "latitude": f"{request.point.latitude:.4f}",
                "longitude": f"{request.point.longitude:.4f}",
                "start_date": first.isoformat(),
                "end_date": last.isoformat(),
                "hourly": "temperature_2m,precipitation",
                "models": "era5_land,era5",
                # Otherwise Open-Meteo corrects temperatures with an elevation model.
                "elevation": "nan",
            }
        )
        days = (last - first).days + 1
        return Chunk(
            location_id=request.location_id,
            url=f"https://{HOST}/v1/archive?{query}",
            role=str(first.year),
            estimated_bytes=days * 24 * 45,
            cost=max(1.0, days / DAYS_PER_CALL),
            is_final=last < self._now().date() - timedelta(days=FINAL_AFTER_DAYS),
        )

    def _pause(self, error: TransientProviderError) -> None:
        text = error.explanation.lower()
        now = self._now()
        if "daily" in text:
            tomorrow = datetime(now.year, now.month, now.day, tzinfo=UTC) + timedelta(days=1)
            seconds = (tomorrow - now).total_seconds() + 300
            raise ProviderPausedError("the daily limit of Open-Meteo is used up", seconds)
        if "hourly" in text:
            raise ProviderPausedError("the hourly limit of Open-Meteo is used up", 3600)
