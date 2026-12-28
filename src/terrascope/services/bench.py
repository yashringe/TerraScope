"""The workbench of the assistant on the real system."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

import sqlalchemy as sa

from terrascope.analytics.operations import Inputs
from terrascope.analytics.study import STATIONS
from terrascope.assistant.words import StationInfo
from terrascope.assistant.workbench import DatasetInfo, Outcome
from terrascope.domain.errors import NotFoundError
from terrascope.domain.geography import Point
from terrascope.domain.lifecycle import RunStatus
from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import RetrievalRequest
from terrascope.services.analysis import AnalysisService
from terrascope.services.ingestion import IngestionService
from terrascope.services.panel import PanelService
from terrascope.storage import runs
from terrascope.storage.catalogue import Catalogue

_SOMEWHERE = Point(51.0, 10.0)
"""For a station without a known position. A DWD station is found by its ID anyway."""

_HALF_A_DAY = timedelta(hours=12)


@dataclass(frozen=True, slots=True)
class _Stored:
    periods: dict[tuple[str, str], DatePeriod]
    points: dict[str, Point]


class SystemBench:
    """Uses the same services as the API. Create a new one for each piece of work."""

    def __init__(
        self,
        engine: sa.Engine,
        catalogue: Catalogue,
        panel: PanelService,
        analysis: AnalysisService,
        ingestion: IngestionService,
    ) -> None:
        self._engine = engine
        self._catalogue = catalogue
        self._panel = panel
        self._analysis = analysis
        self._ingestion = ingestion
        self._stations: list[StationInfo] | None = None
        self._stored: _Stored | None = None

    def panel_id(self) -> UUID | None:
        """Return the newest panel."""
        return self._catalogue.newest_panel()

    def stations(self) -> Sequence[StationInfo]:
        """Return the stations that the panel selection has seen, and all others with data."""
        if self._stations is None:
            panel_id = self.panel_id()
            known = self._panel.result(panel_id).stations if panel_id else []
            found = {
                s.location_id: StationInfo(s.location_id, s.name, s.state, s.point) for s in known
            }
            stored = self._read_stored()
            for dataset_id, location_id in stored.periods:
                if dataset_id == STATIONS and location_id not in found:
                    point = stored.points.get(location_id, _SOMEWHERE)
                    found[location_id] = StationInfo(location_id, location_id, "", point)
            self._stations = list(found.values())
        return self._stations

    def datasets(self) -> Sequence[DatasetInfo]:
        """Return the catalogue."""
        return [
            DatasetInfo(
                item["id"],
                item["title"],
                tuple(item["variables"]),
                item["version_count"],
                # A German day can start at 23:00 UTC on the day before. Its middle does not.
                DatePeriod(
                    (item["first_interval_start"] + _HALF_A_DAY).date(),
                    (item["last_interval_end"] + _HALF_A_DAY).date(),
                )
                if item["version_count"]
                else None,
            )
            for item in self._catalogue.datasets()
        ]

    def panel_period(self, dataset_id: str) -> DatePeriod | None:
        """Return the days that every station of the panel has."""
        panel_id = self.panel_id()
        if panel_id is None:
            return None
        periods = []
        for member in self._panel.result(panel_id).members:
            period = self._read_stored().periods.get((dataset_id, member.location_id))
            if period is None:
                return None
            periods.append(period)
        start, end = max(p.start for p in periods), min(p.end for p in periods)
        return DatePeriod(start, end) if start < end else None

    def station_period(self, dataset_id: str, station: StationInfo) -> DatePeriod | None:
        """Return the longest stored period of a station."""
        return self._read_stored().periods.get((dataset_id, station.location_id))

    def find_version(
        self, dataset_id: str, station: StationInfo, period: DatePeriod
    ) -> UUID | None:
        """Return the newest version that covers a period."""
        with self._engine.connect() as connection:
            return runs.find_version(
                connection, dataset_id, station.location_id, station.point, period
            )

    def submit(self, inputs: Inputs, key: str) -> UUID:
        """Start a calculation."""
        return self._analysis.submit(inputs, key)

    def retrieve(self, station: StationInfo, period: DatePeriod, key: str) -> UUID:
        """Start the download of one DWD station."""
        return self._ingestion.submit(STATIONS, RetrievalRequest(station.location_id, period), key)

    def outcome(self, run_id: UUID) -> Outcome:
        """Look at a run. It may have stored something, so what is known is read again."""
        self._stored = None
        try:
            record = self._catalogue.run(run_id)
        except NotFoundError:
            return Outcome(RunStatus.FAILED)
        with self._engine.connect() as connection:
            attributions = runs.attributions_of(connection, run_id)
        return Outcome(RunStatus(record["status"]), record["result"], attributions)

    def _read_stored(self) -> _Stored:
        if self._stored is None:
            stored = _Stored({}, {})
            for item in self._catalogue.coverage():
                key = (item["dataset_id"], item["location_id"])
                period = DatePeriod(item["start"], item["end"])
                known = stored.periods.get(key)
                if known is None or period.days > known.days:
                    stored.periods[key] = period
                if item["latitude"] is not None:
                    point = Point(item["latitude"], item["longitude"])
                    stored.points[item["location_id"]] = point
            self._stored = stored
        return self._stored
