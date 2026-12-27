"""How far a second source agrees with a station."""

import math
from datetime import date, timedelta
from typing import Literal, Self
from uuid import UUID

import pyarrow as pa
import pyarrow.compute as pc
from pydantic import BaseModel, ConfigDict, Field, model_validator

from terrascope.analytics.align import HOURLY_SOURCE, aggregate_to_windows
from terrascope.domain.observations import Quality
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import VARIABLES

MIN_COVERAGE_PERCENT = 80


class CompareInputs(BaseModel):
    """What to compare."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: Literal["compare"] = "compare"
    station_version_id: UUID = Field(description="Version with daily station observations")
    other_version_id: UUID = Field(description="Version with hourly values at the same place")
    location_id: str = Field(max_length=64, examples=["00433"])
    variable: str = Field(max_length=64, examples=["precipitation_sum"])
    start: date = Field(description="First day", examples=["2015-01-01"])
    end: date = Field(description="Day after the last day", examples=["2026-01-01"])

    @model_validator(mode="after")
    def _is_meaningful(self) -> Self:
        DatePeriod(self.start, self.end)
        if self.variable not in HOURLY_SOURCE:
            raise ValueError(f"unknown daily variable, expected one of {sorted(HOURLY_SOURCE)}")
        return self

    def versions(self) -> dict[str, UUID]:
        """Return the dataset versions that the operation reads, by role."""
        return {"station": self.station_version_id, "other": self.other_version_id}


class CompareResult(BaseModel):
    """Differences are the other source minus the station."""

    unit: str
    reason: str | None = Field(description="Why there are no values")
    validation_type: Literal["internal_consistency"] = Field(
        default="internal_consistency",
        description="The sources share inputs, so agreement does not show that either is right",
    )
    station_mean: float | None
    other_mean: float | None
    mean_difference: float | None
    mean_absolute_difference: float | None
    root_mean_square_difference: float | None
    days_expected: int
    days_compared: int
    days_without_station_value: int
    days_without_other_value: int = Field(description="The station has a value")
    coverage: float
    warnings: list[str]


def compare_sources(inputs: CompareInputs, tables: dict[str, pa.Table]) -> CompareResult:
    """Compare daily values over the station's own measurement windows."""
    variable = VARIABLES[inputs.variable]
    period = DatePeriod(inputs.start, inputs.end)
    station = tables["station"].to_pandas()
    station = station[
        (station["location_id"] == inputs.location_id)
        & (station["variable"] == variable.name)
        & station["value"].notna()
        & (station["quality"] != Quality.REJECTED)
    ]
    middle = station["interval_start"] + timedelta(hours=12)
    days = middle.dt.date
    station = station[(days >= period.start) & (days < period.end)]
    other = tables["other"]
    other = other.filter(pc.field("location_id") == inputs.location_id)
    aligned = aggregate_to_windows(other, station, variable)

    both = aligned.notna()
    compared = int(both.sum())
    reason = None
    if compared * 100 < period.days * MIN_COVERAGE_PERCENT:
        reason = (
            f"only {compared} of {period.days} days have a value in both sources,"
            f" and {MIN_COVERAGE_PERCENT}% are needed"
        )
    observed = [] if reason else station.loc[both, "value"].tolist()
    modelled = [] if reason else aligned[both].tolist()
    differences = [b - a for a, b in zip(observed, modelled, strict=True)]
    squared = _mean([d * d for d in differences])
    return CompareResult(
        unit=variable.unit,
        reason=reason,
        station_mean=_mean(observed),
        other_mean=_mean(modelled),
        mean_difference=_mean(differences),
        mean_absolute_difference=_mean([abs(d) for d in differences]),
        root_mean_square_difference=None if squared is None else math.sqrt(squared),
        days_expected=period.days,
        days_compared=compared,
        days_without_station_value=period.days - len(station),
        days_without_other_value=len(station) - compared,
        coverage=compared / period.days,
        warnings=[],
    )


def _mean(values: list[float]) -> float | None:
    return math.fsum(values) / len(values) if values else None
