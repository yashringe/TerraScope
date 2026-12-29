"""Provider for DWD daily station observations ("daily KL")."""

import re
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta

import pyarrow as pa

from terrascope.domain.errors import ParseError, PermanentProviderError
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN, PRECIPITATION_SUM
from terrascope.providers.base import (
    Chunk,
    DatasetDescription,
    Limit,
    MergeResult,
    Origin,
    ParsedData,
    RawObject,
    Reading,
    RetrievalRequest,
    read_separately,
)
from terrascope.providers.dwd.merge import merge_releases
from terrascope.providers.dwd.parser import EARLIEST_SUPPORTED, parse_archive
from terrascope.providers.dwd.stations import STATION_LIST
from terrascope.providers.http import HttpClient

HOST = "opendata.dwd.de"
BASE_URL = f"https://{HOST}/climate_environment/CDC/observations_germany/climate/daily/kl"

HISTORICAL = "historical"
RECENT = "recent"

_STATION_ID = re.compile(r"[0-9]{5}")
_HISTORICAL_FILE = re.compile(
    r'href="(tageswerte_KL_([0-9]{5})_([0-9]{8})_([0-9]{8})_hist\.zip)".*?\s([0-9]+)\s*$',
    re.MULTILINE,
)
_RECENT_FILE = re.compile(
    r'href="(tageswerte_KL_([0-9]{5})_akt\.zip)".*?\s([0-9]+)\s*$', re.MULTILINE
)


class DwdDailyProvider:
    """Retrieves daily mean temperature and precipitation for one station at a time.

    Args:
        http: Client that is allowed to contact ``HOST``. The caller owns and closes it.
    """

    def __init__(self, http: HttpClient) -> None:
        self._http = http

    def describe(self) -> DatasetDescription:
        """Return dataset metadata without any network access."""
        return DatasetDescription(
            dataset_id="dwd-daily-kl",
            title="Daily station observations for Germany",
            provider="Deutscher Wetterdienst (DWD)",
            origin=Origin.OBSERVED,
            variables=(AIR_TEMPERATURE_MEAN.name, PRECIPITATION_SUM.name),
            licence="CC BY 4.0",
            attribution="Source: Deutscher Wetterdienst (DWD), CC BY 4.0, data processed",
            documentation_url=f"{BASE_URL}/DESCRIPTION_obsgermany-climate-daily-kl_en.pdf",
        )

    def limits(self) -> Sequence[Limit]:
        """Return nothing, because DWD states no limits."""
        return ()

    def check(self, request: RetrievalRequest) -> None:
        """Reject malformed station IDs and periods the parser does not support."""
        if not _STATION_ID.fullmatch(request.location_id):
            raise PermanentProviderError(
                f"DWD station IDs have five digits, got {request.location_id!r}"
            )
        if request.period.start < EARLIEST_SUPPORTED:
            raise PermanentProviderError(f"DWD data before {EARLIEST_SUPPORTED} is not supported")

    def plan(self, request: RetrievalRequest) -> Sequence[Chunk]:
        """Choose the historical file, the recent file or both.

        Raises:
            PermanentProviderError: If the station ID is malformed or DWD has no such file.
        """
        self.check(request)
        station = request.location_id
        chunks: list[Chunk] = []
        historical_end: date | None = None
        for name, found, _, end, size in _HISTORICAL_FILE.findall(self._listing(HISTORICAL)):
            if found == station:
                historical_end = datetime.strptime(end, "%Y%m%d").date()
                if request.period.start <= historical_end:
                    chunks.append(_chunk(station, HISTORICAL, name, size))
        if historical_end is None or request.period.end > historical_end + timedelta(days=1):
            for name, found, size in _RECENT_FILE.findall(self._listing(RECENT)):
                if found == station:
                    chunks.append(_chunk(station, RECENT, name, size))
        if not chunks:
            raise PermanentProviderError(f"DWD has no file for station {station} in this period")
        return chunks

    def plan_screening(self, period: DatePeriod) -> tuple[Chunk, Sequence[Chunk]]:
        """Plan what is needed to compare all stations that measure until the end of a period.

        Returns:
            The list of all stations, and one historical archive for each station.
        """
        stations = Chunk("all", f"{BASE_URL}/{HISTORICAL}/{STATION_LIST}", "stations", 300_000)
        last_day = f"{period.end - timedelta(days=1):%Y%m%d}"
        archives = [
            _chunk(station, HISTORICAL, name, size)
            for name, station, _, end, size in _HISTORICAL_FILE.findall(self._listing(HISTORICAL))
            if end >= last_day
        ]
        if not archives:
            raise PermanentProviderError(f"DWD has no historical file that reaches {last_day}")
        return stations, archives

    def fetch(self, chunk: Chunk) -> RawObject:
        """Download one station archive."""
        content = self._http.get(chunk.url)
        return RawObject(chunk=chunk, content=content, retrieved_at=datetime.now(UTC))

    def read(self, raw: Iterable[RawObject], period: DatePeriod) -> Reading:
        """Convert the files to canonical observations."""
        return read_separately(self, raw, period)

    def parse(self, raw: RawObject, period: DatePeriod) -> ParsedData:
        """Convert a station archive to canonical observations."""
        return parse_archive(raw.content, raw.chunk.location_id, period)

    def combine(self, tables: Sequence[pa.Table]) -> MergeResult:
        """Merge the releases. ``plan`` lists the historical one first, and it wins."""
        if len(tables) == 1:
            return MergeResult(tables[0], replaced_rows=0, changed_values=0)
        historical, recent = tables
        return merge_releases(historical, recent)

    def _listing(self, folder: str) -> str:
        page = self._http.get(f"{BASE_URL}/{folder}/").decode("latin-1")
        pattern = _HISTORICAL_FILE if folder == HISTORICAL else _RECENT_FILE
        if not pattern.search(page):
            raise ParseError(f"DWD listing for {folder!r} has an unexpected format")
        return page


def _chunk(station: str, role: str, filename: str, size: str) -> Chunk:
    return Chunk(
        location_id=station,
        url=f"{BASE_URL}/{role}/{filename}",
        role=role,
        estimated_bytes=int(size),
        # The name of a historical file contains its period, and a yearly release gets a new one.
        is_final=role == HISTORICAL,
    )
