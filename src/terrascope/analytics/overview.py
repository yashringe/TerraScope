"""What the pages of the dashboard show about stored data and finished work."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc

from terrascope.analytics.align import HOURLY_SOURCE, aggregate_to_windows
from terrascope.analytics.change import TrendInputs, TrendResult
from terrascope.analytics.monthly import (
    Values,
    daily_values,
    in_season,
    normals_of,
    to_monthly,
    to_yearly,
)
from terrascope.analytics.quality import QualityReport
from terrascope.analytics.series import MONTHLY_VARIABLES, yearly_scale
from terrascope.analytics.study import Study
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE, VARIABLES, Variable

_DAY = pd.Timedelta(days=1)


@dataclass(frozen=True, slots=True)
class StoredSource:
    """The dataset version of one place that covers the most days."""

    dataset_id: str
    version_id: UUID
    first: date
    last: date
    """The last day itself."""


@dataclass(frozen=True, slots=True)
class Place:
    """A place with stored data."""

    location_id: str
    name: str
    state: str
    latitude: float | None
    longitude: float | None
    """Null for a whole state, and if the provider gives no position."""

    in_panel: bool
    sources: Sequence[StoredSource]


@dataclass(frozen=True, slots=True)
class Trend:
    """A finished estimate of the change at one place."""

    run_id: UUID
    place: str
    inputs: TrendInputs
    result: TrendResult


@dataclass(frozen=True, slots=True)
class Progress:
    """How far the retrieval of a panel from one source is."""

    dataset_id: str
    start: str
    end: str
    done: int
    total: int
    others: Mapping[str, int]
    """Stations by status, for all that are not done."""


@dataclass(frozen=True, slots=True)
class Report:
    """A page that a finished run offers."""

    run_id: UUID
    created_at: datetime
    title: str
    path: str


@dataclass(frozen=True, slots=True)
class Overview:
    """Everything on the start page."""

    places: Sequence[Place]
    study: Study | None
    """The newest study of Germany."""

    trends: Sequence[Trend]
    more_trends: bool
    progress: Sequence[Progress]
    reports: Sequence[Report]
    unfinished: Mapping[str, int]
    """Runs by status."""

    workers: int


@dataclass(frozen=True, slots=True)
class SeriesSummary:
    """One variable of one place, reduced to what fits in two charts."""

    variable: str
    years: Sequence[tuple[int, float]]
    """Mean of each year, or its sum for an amount. Only years with every month."""

    incomplete_years: Sequence[int]
    calendar: Sequence[tuple[int, float]]
    """Average of each calendar month."""

    months_used: int
    months_expected: int
    from_hours: bool


@dataclass(frozen=True, slots=True)
class PlaceData:
    """Everything on the page about one dataset version."""

    place: Place
    source: StoredSource
    attribution: str
    is_synthetic: bool
    run_id: UUID
    created_at: datetime
    series: Sequence[SeriesSummary]
    quality: QualityReport
    warnings: Sequence[str]
    """New methods and moves, which can look like a change of the weather."""

    trends: Sequence[Trend]
    downloads: Sequence[Mapping[str, object]]


def summarise_series(observations: pa.Table, location_id: str) -> list[SeriesSummary]:
    """Reduce every variable of a place to years and calendar months. Nothing is filled in."""
    rows = observations.filter(pc.field("location_id") == location_id)
    names = set(pc.unique(rows["variable"]).to_pylist())
    if AIR_TEMPERATURE.name in names:
        return [
            _summarise(_from_hours(rows, VARIABLES[name]), VARIABLES[name], from_hours=True)
            for name, source in HOURLY_SOURCE.items()
            if source.name in names
        ]
    return [
        _summarise(daily_values(rows, location_id, VARIABLES[name]), VARIABLES[name])
        for name in MONTHLY_VARIABLES
        if name in names
    ]


def _from_hours(hourly: pa.Table, variable: Variable) -> Values:
    """Average or sum the hours of each day in UTC."""
    first = pc.min(hourly["interval_start"]).as_py()
    last = pc.max(hourly["interval_end"]).as_py()
    days = pd.date_range(pd.Timestamp(first).floor("D"), pd.Timestamp(last), inclusive="left")
    windows = pd.DataFrame({"interval_start": days, "interval_end": days + _DAY})
    values = aggregate_to_windows(hourly, windows, variable)
    return pd.Series(values.to_numpy(), index=days.tz_localize(None), dtype="float64").dropna()


def _summarise(daily: Values, variable: Variable, *, from_hours: bool = False) -> SeriesSummary:
    if daily.empty:
        return SeriesSummary(variable.name, [], [], [], 0, 0, from_hours)
    days = pd.DatetimeIndex(daily.index)
    first, last = days.min().to_period("M"), days.max().to_period("M")
    period = DatePeriod(first.start_time.date(), (last + 1).start_time.date())
    monthly = to_monthly(daily, variable, period)
    compared = in_season(monthly, variable)
    factor, _ = yearly_scale(variable)
    years = to_yearly(compared, len(variable.season)) * factor
    calendar = normals_of(monthly, period).dropna()
    return SeriesSummary(
        variable=variable.name,
        years=[(int(str(year)), float(value)) for year, value in years.dropna().items()],
        incomplete_years=[int(str(year)) for year in years[years.isna()].index],
        calendar=[(int(str(month)), float(value)) for month, value in calendar.items()],
        months_used=int(compared.notna().sum()),
        months_expected=len(compared),
        from_hours=from_hours,
    )
