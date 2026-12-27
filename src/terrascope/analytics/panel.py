"""Choosing a fixed panel of stations by a documented rule.

The rule sees where a station is and how complete its record is. It never sees a trend, so it
cannot prefer stations that show one.
"""

from collections import Counter
from collections.abc import Callable, Hashable, Mapping, Sequence
from datetime import date
from enum import StrEnum
from itertools import pairwise
from typing import Self

import pandas as pd
import pyarrow as pa
from pydantic import BaseModel, ConfigDict, Field, model_validator

from terrascope.domain.geography import STATE_AREAS_KM2, Point, distance_km
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN, PRECIPITATION_SUM

METHOD_VERSION = "1"
"""Must change whenever the same criteria could give another panel."""

VARIABLES = (AIR_TEMPERATURE_MEAN.name, PRECIPITATION_SUM.name)
COAST_KM = 50.0
THIN_GROUP = 3
"""Results must not be extended to a group with fewer stations than this."""


class Band(StrEnum):
    """Elevation band."""

    LOW = "below 200 m"
    MIDDLE = "200 to 500 m"
    HIGH = "above 500 m"


class Criteria(BaseModel):
    """What a station must fulfil, and how many are wanted."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    size: int = Field(default=48, ge=16, le=200, description="At least one for each state")
    start: date = Field(default=date(1991, 1, 1), description="First day of the record")
    end: date = Field(default=date(2026, 1, 1), description="Day after the last day")
    min_completeness: float = Field(default=0.95, ge=0.5, le=1.0)
    max_gap_days: int = Field(default=31, ge=0)
    max_elevation_change_m: float = Field(default=50.0, ge=0)

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        DatePeriod(self.start, self.end)
        return self


class Record(BaseModel):
    """How complete one variable is."""

    completeness: float
    longest_gap_days: int


class Station(BaseModel):
    """What the selection and the report know about one station."""

    location_id: str
    name: str
    state: str
    latitude: float
    longitude: float
    elevation_m: float
    band: Band
    records: dict[str, Record]
    relocations: int
    elevation_change_m: float
    coastal: bool
    urban: bool
    climate: str
    rejected_because: list[str]

    @property
    def point(self) -> Point:
        """Position of the station today."""
        return Point(self.latitude, self.longitude)


class Member(Station):
    """A chosen station."""

    weight: float = Field(description="Share of a national average. All weights add up to 1")


class Group(BaseModel):
    """One property value, in the panel and among all active stations."""

    property: str
    value: str
    panel: int
    active: int
    thin: bool = Field(description="Too few stations to say anything about this group")


class PanelResult(BaseModel):
    """The panel and everything needed to judge how representative it is."""

    method_version: str = METHOD_VERSION
    criteria: Criteria
    members: list[Member]
    groups: list[Group]
    stations: list[Station] = Field(description="All active stations, with reasons for rejection")
    states_without_station: list[str]
    warnings: list[str]


def band_of(elevation_m: float) -> Band:
    """Return the elevation band."""
    if elevation_m < 200:
        return Band.LOW
    return Band.MIDDLE if elevation_m <= 500 else Band.HIGH


def measure_record(observations: pa.Table, variable: str, period: DatePeriod) -> Record:
    """Measure how complete a variable is. Gaps at the edges of the period count as well."""
    days = _daily(observations, variable).index
    days = days[(days >= pd.Timestamp(period.start)) & (days < pd.Timestamp(period.end))].unique()
    edges = [
        pd.Timestamp(period.start) - pd.Timedelta(days=1),
        *days.sort_values(),
        pd.Timestamp(period.end),
    ]
    longest = max((after - before).days - 1 for before, after in pairwise(edges))
    return Record(completeness=len(days) / period.days, longest_gap_days=longest)


def classify_climate(observations: pa.Table) -> str:
    """Return the temperature part of the Köppen-Geiger class, with 0 °C between C and D.

    The part for rainfall is left out, because Germany has no dry season. A calendar month needs
    ten years with at least 25 values each.
    """
    daily = _daily(observations, AIR_TEMPERATURE_MEAN.name)
    by_month = daily.groupby([daily.index.year, daily.index.month])  # type: ignore[attr-defined]
    monthly = by_month.mean()[by_month.count() >= 25]
    years = monthly.groupby(level=1)
    normal = years.mean()[years.count() >= 10]
    if len(normal) < 12:
        return "unknown"
    warmest, coldest = normal.max(), normal.min()
    if warmest < 10:
        return "E, no month above 10 °C"
    group = "C, mild winter" if coldest > 0 else "D, cold winter"
    if warmest >= 22:
        return f"{group}, hot summer"
    return f"{group}, warm summer" if (normal >= 10).sum() >= 4 else f"{group}, cool summer"


def _daily(observations: pa.Table, variable: str) -> "pd.Series[float]":
    frame = observations.to_pandas()
    frame = frame[(frame["variable"] == variable) & frame["value"].notna()]
    # The middle of a measurement window is always on the day that the provider means.
    days = (frame["interval_start"] + pd.Timedelta(hours=12)).dt.tz_localize(None).dt.normalize()
    return pd.Series(frame["value"].to_numpy(), index=pd.DatetimeIndex(days))


def find_reasons(
    records: Mapping[str, Record], elevation_change_m: float, criteria: Criteria
) -> list[str]:
    """Name every criterion that a station fails."""
    reasons = []
    for variable, record in records.items():
        if record.completeness < criteria.min_completeness:
            reasons.append(f"{variable}: {record.completeness:.1%} complete")
        if record.longest_gap_days > criteria.max_gap_days:
            reasons.append(f"{variable}: gap of {record.longest_gap_days} days")
    if elevation_change_m > criteria.max_elevation_change_m:
        reasons.append(f"moved by {elevation_change_m:.0f} m in elevation")
    return reasons


def apportion[K: Hashable](
    total: int, weights: Mapping[K, float], capacity: Mapping[K, int]
) -> dict[K, int]:
    """Share seats in proportion to the weights, with at least one for each key if possible.

    This is the Sainte-Laguë method: each seat goes to the key that is furthest below its share.
    No key gets more than its capacity.
    """
    keys = [key for key in weights if capacity.get(key, 0) > 0]
    seats = dict.fromkeys(weights, 0)
    for _ in range(min(total, sum(capacity[key] for key in keys))):
        open_keys = [key for key in keys if seats[key] < capacity[key]]
        empty = [key for key in open_keys if seats[key] == 0]
        best = max(empty or open_keys, key=lambda key: weights[key] / (2 * seats[key] + 1))
        seats[best] += 1
    return seats


def select_panel(stations: Sequence[Station], criteria: Criteria) -> PanelResult:
    """Choose the panel. The same input always gives the same panel."""
    stations = sorted(stations, key=lambda station: station.location_id)
    candidates = [station for station in stations if not station.rejected_because]
    seats = apportion(
        criteria.size, STATE_AREAS_KM2, Counter(station.state for station in candidates)
    )
    chosen: list[Station] = []
    for state in sorted(STATE_AREAS_KM2):
        active = Counter(station.band for station in stations if station.state == state)
        local = [station for station in candidates if station.state == state]
        # Bands get seats like the network itself, so mountains are neither lost nor overweighted.
        bands = apportion(
            seats[state],
            {band: float(active[band]) for band in Band},
            Counter(station.band for station in local),
        )
        for band in Band:
            pool = [station for station in local if station.band is band]
            for _ in range(bands[band]):
                best = min(pool, key=lambda station: _rank(station, chosen))
                pool.remove(best)
                chosen.append(best)

    without = [state for state, count in seats.items() if count == 0]
    covered = sum(area for state, area in STATE_AREAS_KM2.items() if seats[state])
    members = [
        Member(
            **station.model_dump(),
            weight=STATE_AREAS_KM2[station.state] / covered / seats[station.state],
        )
        for station in chosen
    ]
    groups = _compare_groups(chosen, stations)
    return PanelResult(
        criteria=criteria,
        members=members,
        groups=groups,
        stations=stations,
        states_without_station=without,
        warnings=_warn(criteria, chosen, without, groups),
    )


def _rank(station: Station, chosen: Sequence[Station]) -> tuple[int, int, float, str]:
    """Order within a group. Smaller is better.

    Completeness is rounded to whole percent. Otherwise a single missing day would decide, and the
    distance between stations would never matter.
    """
    completeness = min(record.completeness for record in station.records.values())
    nearest = min((distance_km(station.point, other.point) for other in chosen), default=0.0)
    return -round(completeness * 100), station.relocations, -nearest, station.location_id


def _compare_groups(chosen: Sequence[Station], active: Sequence[Station]) -> list[Group]:
    properties: dict[str, Callable[[Station], str]] = {
        "state": lambda station: station.state,
        "elevation": lambda station: str(station.band),
        "coast": lambda station: f"within {COAST_KM:.0f} km" if station.coastal else "inland",
        "surroundings": lambda station: "urban" if station.urban else "rural",
        "climate": lambda station: station.climate,
    }
    order = {str(band): position for position, band in enumerate(Band)}
    groups = []
    for name, value_of in properties.items():
        in_panel = Counter(value_of(station) for station in chosen)
        in_network = Counter(value_of(station) for station in active)
        groups += [
            Group(
                property=name,
                value=value,
                panel=in_panel[value],
                active=in_network[value],
                thin=in_panel[value] < THIN_GROUP,
            )
            for value in sorted(in_network, key=lambda value: (order.get(value, 0), value))
        ]
    return groups


def _warn(
    criteria: Criteria, chosen: Sequence[Station], without: list[str], groups: list[Group]
) -> list[str]:
    warnings = []
    if len(chosen) < criteria.size:
        warnings.append(f"Only {len(chosen)} of {criteria.size} stations could be chosen.")
    if without:
        warnings.append(f"No station fulfils the criteria in {', '.join(without)}.")
    if thin := [f"{group.value} ({group.panel})" for group in groups if group.thin]:
        warnings.append(
            f"These groups have fewer than {THIN_GROUP} stations, so results must not be"
            f" extended to them: {', '.join(thin)}."
        )
    return warnings
