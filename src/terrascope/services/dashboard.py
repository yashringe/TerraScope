"""What the dashboard shows. It only reads, so a visit can never start or change anything."""

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from terrascope.analytics.change import TrendInputs, TrendResult
from terrascope.analytics.overview import (
    Overview,
    Place,
    PlaceData,
    Progress,
    Report,
    StoredSource,
    Trend,
    summarise_series,
)
from terrascope.analytics.panel import PanelResult
from terrascope.domain.lifecycle import RunStatus
from terrascope.domain.periods import DatePeriod
from terrascope.reference import states
from terrascope.services.analysis import AnalysisService, find_warnings
from terrascope.services.panel import PanelService
from terrascope.services.quality import QualityService
from terrascope.storage.catalogue import Catalogue, Record
from terrascope.storage.statistics import count_unfinished, count_workers
from terrascope.storage.versions import VersionStore

MAX_TRENDS = 12
MAX_REPORTS = 10
_HALF_A_DAY = timedelta(hours=12)


class DashboardService:
    """Collects what is stored and what came out of it.

    Conversations with the assistant are left out. They contain what a person wrote, and reading
    them needs the key.
    """

    def __init__(
        self,
        engine: sa.Engine,
        catalogue: Catalogue,
        versions: VersionStore,
        panels: PanelService,
        analyses: AnalysisService,
        quality: QualityService,
    ) -> None:
        self._engine = engine
        self._catalogue = catalogue
        self._versions = versions
        self._panels = panels
        self._analyses = analyses
        self._quality = quality

    def overview(self) -> Overview:
        """Return everything on the start page."""
        panel_id = self._catalogue.newest_panel()
        panel = self._panels.result(panel_id) if panel_id else None
        places = _list_places(self._catalogue.stored_places(), panel)
        names = {place.location_id: place.name for place in places}
        studies = self._catalogue.results("regional_change", MAX_REPORTS)
        trends = self._catalogue.results("trend_analysis", MAX_TRENDS + 1)
        with self._engine.connect() as connection:
            unfinished = count_unfinished(connection)
            workers = count_workers(connection)
        by_status: Counter[str] = Counter()
        for (_, status), count in unfinished.items():
            by_status[status] += count
        return Overview(
            places=places,
            study=self._analyses.study(studies[0]["id"]) if studies else None,
            trends=[_to_trend(record, names) for record in trends[:MAX_TRENDS]],
            more_trends=len(trends) > MAX_TRENDS,
            progress=_sum_up(self._catalogue.progress(panel_id)) if panel_id else [],
            reports=_list_reports(studies, self._catalogue.finished_panels(MAX_REPORTS)),
            unfinished=by_status,
            workers=workers,
        )

    def place(self, version_id: UUID) -> PlaceData:
        """Return everything on the page about one dataset version.

        Raises:
            NotFoundError: If the version does not exist.
            VersionUnavailableError: If it is not ready or damaged.
        """
        version = self._catalogue.version(version_id)
        observations = self._versions.read(version_id)
        panel_id = self._catalogue.newest_panel()
        panel = self._panels.result(panel_id) if panel_id else None
        location_id = version["location_id"]
        place = next(
            item
            for item in _list_places(self._catalogue.stored_places(), panel)
            if item.location_id == location_id
        )
        trends = [
            _to_trend(record, {location_id: place.name})
            for record in self._catalogue.results("trend_analysis", MAX_TRENDS, version_id)
        ]
        source = _to_source({**version, "version_id": version["id"]})
        period = DatePeriod(source.first, source.last + timedelta(days=1))
        quality = self._quality.report(version_id)
        warnings = [
            warning
            for item in quality.variables
            for warning in find_warnings(item.variable, period, version["summary"])
        ]
        return PlaceData(
            place=place,
            source=source,
            attribution=version["attribution"],
            is_synthetic=version["origin"] == "synthetic",
            run_id=version["run_id"],
            created_at=version["created_at"],
            series=summarise_series(observations, location_id),
            quality=quality,
            warnings=list(dict.fromkeys(warnings)),
            trends=trends,
            downloads=self._catalogue.downloads(version["run_id"]),
        )


def _list_places(records: Sequence[Record], panel: PanelResult | None) -> list[Place]:
    """Put the sources of each place together. The name comes from the panel selection."""
    known = {station.location_id: station for station in panel.stations} if panel else {}
    chosen = {member.location_id for member in panel.members} if panel else set()
    regions = states()
    grouped: defaultdict[str, list[Record]] = defaultdict(list)
    for record in records:
        grouped[record["location_id"]].append(record)
    places = []
    for location_id, items in grouped.items():
        station = known.get(location_id)
        region = regions.get(location_id)
        name = station.name if station else region.name if region else f"Station {location_id}"
        located = next((item for item in items if item["latitude"] is not None), None)
        places.append(
            Place(
                location_id=location_id,
                name=name,
                state=station.state if station else "",
                latitude=located["latitude"] if located else None,
                longitude=located["longitude"] if located else None,
                in_panel=location_id in chosen,
                sources=[_to_source(item) for item in items],
            )
        )
    return sorted(places, key=lambda place: (place.name, place.location_id))


def _to_source(record: Record) -> StoredSource:
    first: datetime = record["first_interval_start"]
    last: datetime = record["last_interval_end"]
    # A German day can start at 23:00 UTC on the day before. Its middle is on the right day.
    return StoredSource(
        dataset_id=record["dataset_id"],
        version_id=record["version_id"],
        first=(first + _HALF_A_DAY).date(),
        last=(last - _HALF_A_DAY).date(),
    )


def _to_trend(record: Record, names: Mapping[str, str]) -> Trend:
    inputs = TrendInputs.model_validate(record["parameters"])
    return Trend(
        run_id=record["id"],
        place=names.get(inputs.location_id, inputs.location_id),
        inputs=inputs,
        result=TrendResult.model_validate(record["result"]),
    )


def _sum_up(records: Sequence[Record]) -> list[Progress]:
    """Turn one line for each status into one line for each source and period."""
    grouped: defaultdict[tuple[str, str, str], dict[str, int]] = defaultdict(dict)
    for item in records:
        key = (item["dataset_id"], item["start"], item["end"])
        grouped[key][item["status"]] = item["stations"]
    return [
        Progress(
            dataset_id=dataset_id,
            start=start,
            end=end,
            done=statuses.get(RunStatus.SUCCEEDED, 0),
            total=sum(statuses.values()),
            others={
                status: count for status, count in statuses.items() if status != RunStatus.SUCCEEDED
            },
        )
        for (dataset_id, start, end), statuses in grouped.items()
    ]


def _list_reports(studies: Sequence[Record], panels: Sequence[Record]) -> list[Report]:
    def years(parameters: Mapping[str, Any]) -> str:
        first, end = (date.fromisoformat(parameters[name]) for name in ("start", "end"))
        return f"{first.year} to {(end - timedelta(days=1)).year}"

    reports = [
        Report(
            record["id"],
            record["created_at"],
            f"Change in Germany, {years(record['parameters'])}",
            f"/api/v1/runs/{record['id']}/report",
        )
        for record in studies
    ] + [
        Report(
            record["id"],
            record["created_at"],
            f"How the panel of up to {record['parameters']['size']} stations was chosen",
            f"/api/v1/panels/{record['id']}/report",
        )
        for record in panels
    ]
    return sorted(reports, key=lambda report: report.created_at, reverse=True)
