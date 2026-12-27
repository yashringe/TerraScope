"""Panels: choosing the stations, and retrieving all of them from a source."""

from collections.abc import Sequence
from itertools import combinations, pairwise
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from terrascope.analytics.panel import (
    COAST_KM,
    VARIABLES,
    Criteria,
    PanelResult,
    Station,
    band_of,
    classify_climate,
    find_reasons,
    measure_record,
    select_panel,
)
from terrascope.analytics.sensitivity import candidates_of, relax
from terrascope.domain.errors import NotFoundError, ParseError, RunConflictError
from terrascope.domain.geography import Point, distance_to_lines_km, has_moved, is_inside
from terrascope.domain.lifecycle import RunStatus
from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import LocationPeriod, ParsedData, RetrievalRequest
from terrascope.providers.dwd import DwdDailyProvider, ListedStation, parse_station_list
from terrascope.reference import coastline, urban_areas
from terrascope.services.downloads import Downloader
from terrascope.services.execution import Checkpoint
from terrascope.services.ingestion import KIND as INGESTION
from terrascope.services.ingestion import IngestionService, to_parameters
from terrascope.storage import queue, runs
from terrascope.storage.schema import run

KIND = "panel"


class PanelService:
    """Chooses panels and starts the ingestion of their stations. A panel is a finished run."""

    def __init__(
        self,
        engine: sa.Engine,
        stations: DwdDailyProvider,
        downloader: Downloader,
        ingestion: IngestionService,
    ) -> None:
        self._engine = engine
        self._stations = stations
        self._downloader = downloader
        self._ingestion = ingestion

    def submit(self, criteria: Criteria, idempotency_key: str | None = None) -> UUID:
        """Queue the selection of a panel. It downloads about 220 MB the first time.

        Raises:
            RunConflictError: If the idempotency key belongs to a different request.
            QueueFullError: If too many runs are unfinished.
        """
        parameters = criteria.model_dump(mode="json")
        with self._engine.begin() as connection:
            run_id, created = runs.create_run(connection, KIND, parameters, idempotency_key)
            if created:
                runs.require_capacity(connection)
                queue.dispatch(connection, run_id)
        return run_id

    def perform(
        self, attempt: runs.Attempt, parameters: dict[str, Any], checkpoint: Checkpoint
    ) -> None:
        """Examine every active station and store the panel. Finished downloads are kept."""
        criteria = Criteria.model_validate(parameters)
        period = DatePeriod(criteria.start, criteria.end)
        list_chunk, archives = self._stations.plan_screening(period)
        raw = self._downloader.get(attempt.run_id, self._stations, list_chunk, checkpoint)
        listed = parse_station_list(raw.content)
        stations = []
        for chunk in archives:
            if chunk.location_id not in listed:
                raise ParseError(f"station {chunk.location_id} is not in the station list")
            raw = self._downloader.get(attempt.run_id, self._stations, chunk, checkpoint)
            parsed = self._stations.parse(raw, period)
            stations.append(describe_station(listed[chunk.location_id], parsed, criteria))
        result = select_panel(stations, criteria).model_dump(mode="json")
        with self._engine.begin() as connection:
            runs.require_current(connection, attempt)
            runs.complete(connection, attempt, RunStatus.SUCCEEDED, result)

    def result(self, panel_id: UUID) -> PanelResult:
        """Return a finished panel.

        Raises:
            NotFoundError: If there is no such panel.
            RunConflictError: If the selection has not succeeded.
        """
        with self._engine.connect() as connection:
            return read_panel(connection, panel_id)

    def ingest(
        self, panel_id: UUID, dataset_id: str, period: DatePeriod, *, candidates: bool = False
    ) -> list[UUID]:
        """Queue one run for each station of a panel.

        Repeating the call is safe. It keeps every run that succeeded or is not finished, and
        starts new ones only for stations whose run failed or was cancelled.

        Args:
            panel_id: Run that chose the panel.
            dataset_id: Source to retrieve.
            period: Days to retrieve.
            candidates: Also retrieve the stations that were suitable but not chosen, and those
                of the panel with relaxed criteria. The sensitivity experiment needs them.

        Returns:
            The runs of all stations. The stations of the panel come first.

        Raises:
            NotFoundError: If there is no such panel or dataset.
            RunConflictError: If the selection of the panel has not succeeded.
            PermanentProviderError: If the provider can never answer the request.
            QueueFullError: If too many runs would be unfinished. Nothing is queued then.
        """
        provider = self._ingestion.provider(dataset_id)
        run_ids = []
        with self._engine.begin() as connection:
            # The lock keeps two simultaneous calls from creating every run twice.
            panel = read_panel(connection, panel_id, lock=True)
            stations = {member.location_id: member.point for member in panel.members}
            if candidates:
                for station in (*candidates_of(panel), *relax(panel).members):
                    stations.setdefault(station.location_id, station.point)
            for location_id, point in stations.items():
                request = RetrievalRequest(location_id, period, point)
                provider.check(request)
                parameters = {
                    **to_parameters(dataset_id, request),
                    "panel_id": str(panel_id),
                }
                run_id = _find(connection, parameters)
                if run_id is None:
                    run_id, _ = runs.create_run(connection, INGESTION, parameters)
                    queue.dispatch(connection, run_id)
                run_ids.append(run_id)
            runs.require_capacity(connection)
        return run_ids


def describe_station(listed: ListedStation, parsed: ParsedData, criteria: Criteria) -> Station:
    """Collect what the selection and the report need to know about one station."""
    period = DatePeriod(criteria.start, criteria.end)
    places = [
        place
        for place in sorted(parsed.location_history, key=lambda place: place.first_day)
        if place.first_day < period.end
        and (place.last_day is None or place.last_day >= period.start)
    ]
    records = {name: measure_record(parsed.observations, name, period) for name in VARIABLES}
    # Two small moves in the same direction matter as much as a large one.
    change = max(
        (abs(a.elevation_m - b.elevation_m) for a, b in combinations(places, 2)), default=0
    )
    point = Point(listed.latitude, listed.longitude)
    return Station(
        location_id=listed.location_id,
        name=listed.name,
        state=listed.state,
        latitude=listed.latitude,
        longitude=listed.longitude,
        elevation_m=listed.elevation_m,
        band=band_of(listed.elevation_m),
        records=records,
        relocations=_count_moves(places),
        elevation_change_m=change,
        coastal=distance_to_lines_km(point, coastline()) <= COAST_KM,
        urban=is_inside(point, urban_areas()),
        climate=classify_climate(parsed.observations),
        rejected_because=find_reasons(records, change, criteria),
    )


def _count_moves(places: Sequence[LocationPeriod]) -> int:
    return sum(
        has_moved(
            Point(before.latitude, before.longitude),
            Point(after.latitude, after.longitude),
            after.elevation_m - before.elevation_m,
        )
        for before, after in pairwise(places)
    )


def read_panel(connection: sa.Connection, panel_id: UUID, *, lock: bool = False) -> PanelResult:
    """Return a finished panel.

    Raises:
        NotFoundError: If there is no such panel.
        RunConflictError: If the selection has not succeeded.
    """
    query = sa.select(run.c.status, run.c.result).where(run.c.id == panel_id, run.c.kind == KIND)
    row = connection.execute(query.with_for_update() if lock else query).one_or_none()
    if row is None:
        raise NotFoundError(f"panel {panel_id} does not exist")
    if row.status != RunStatus.SUCCEEDED:
        raise RunConflictError(f"the selection of panel {panel_id} is {row.status}")
    return PanelResult.model_validate(row.result)


def _find(connection: sa.Connection, parameters: dict[str, Any]) -> UUID | None:
    """Return the newest run for the same request that succeeded or still can."""
    return connection.execute(
        sa.select(run.c.id)
        .where(
            run.c.kind == INGESTION,
            run.c.parameters == parameters,
            run.c.status.not_in((RunStatus.FAILED, RunStatus.CANCELLED)),
        )
        .order_by(run.c.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
