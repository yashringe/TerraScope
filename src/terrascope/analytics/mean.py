"""The mean of one variable at one location over a period."""

import math
from datetime import date, timedelta
from itertools import pairwise
from typing import Literal, Self
from uuid import UUID

import pyarrow as pa
import pyarrow.compute as pc
from pydantic import BaseModel, ConfigDict, Field, model_validator

from terrascope.domain.errors import SchemaError
from terrascope.domain.observations import Quality
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN, VARIABLES, VariableKind

MIN_COVERAGE_PERCENT = 80
"""A mean of fewer days could describe the gaps instead of the environment."""

LONG_GAP_DAYS = 31
"""Coverage alone can hide that a whole season or several years are missing."""

_DAY = timedelta(days=1)


class MeanInputs(BaseModel):
    """What to average."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: Literal["mean"] = "mean"
    version_id: UUID = Field(description="Dataset version that holds the observations")
    location_id: str = Field(max_length=64, examples=["03164"])
    variable: str = Field(max_length=64, examples=["air_temperature_mean"])
    start: date = Field(description="First day", examples=["1994-01-01"])
    end: date = Field(description="Day after the last day", examples=["2024-01-01"])

    @model_validator(mode="after")
    def _is_meaningful(self) -> Self:
        DatePeriod(self.start, self.end)
        variable = VARIABLES.get(self.variable)
        if variable is None:
            raise ValueError(f"unknown variable, expected one of {sorted(VARIABLES)}")
        if variable.kind is not VariableKind.STATE:
            raise ValueError(f"{variable.name} is an amount, which is summed and not averaged")
        if variable is not AIR_TEMPERATURE_MEAN:
            raise ValueError(f"{variable.name} has no daily values, which the mean needs")
        return self

    def versions(self) -> dict[str, UUID]:
        """Return the dataset versions that the operation reads, by role."""
        return {"observations": self.version_id}


class MeanResult(BaseModel):
    """A mean and the days it is based on. The four counts add up to ``days_expected``."""

    value: float | None = Field(description="Null if too many days have no usable value")
    unit: str
    reason: str | None = Field(description="Why there is no value")
    standard_deviation: float | None = Field(
        description="Spread of the daily values. It is not the uncertainty of the mean"
    )
    minimum: float | None
    maximum: float | None
    days_expected: int
    days_used: int
    days_missing: int = Field(description="Reported by the provider without a value")
    days_rejected: int = Field(description="Excluded because of their quality")
    days_absent: int = Field(description="Not in the dataset version")
    days_unchecked: int = Field(description="Used, but without a quality check by TerraScope")
    coverage: float = Field(description="Used days divided by expected days")
    longest_gap_days: int = Field(description="Longest run of days without a used value")
    warnings: list[str] = Field(description="What to consider before trusting the value")


def calculate_mean(inputs: MeanInputs, tables: dict[str, pa.Table]) -> MeanResult:
    """Average the daily values of the period. Nothing is filled in.

    Raises:
        SchemaError: If the values are not daily, or a day has more than one.
    """
    period = DatePeriod(inputs.start, inputs.end)
    rows = (
        tables["observations"]
        .filter(
            (pc.field("location_id") == inputs.location_id)
            & (pc.field("variable") == inputs.variable)
        )
        .select(["interval_start", "interval_end", "value", "quality"])
    )

    values: list[float] = []
    used: list[date] = []
    days: set[date] = set()
    missing = rejected = unchecked = 0
    for row in rows.to_pylist():
        if row["interval_end"] - row["interval_start"] != _DAY:
            raise SchemaError("the mean needs daily values")
        # A German day can start at 23:00 UTC on the day before. Its middle is on the right day.
        day = (row["interval_start"] + _DAY / 2).date()
        if day not in period:
            continue
        if day in days:
            raise SchemaError(f"{day} has more than one value")
        days.add(day)
        if row["value"] is None:
            missing += 1
        elif row["quality"] == Quality.REJECTED:
            rejected += 1
        else:
            values.append(row["value"])
            used.append(day)
            unchecked += row["quality"] == Quality.UNCHECKED

    reason = None
    if not rows.num_rows:
        reason = f"the version has no {inputs.variable} for location {inputs.location_id}"
    elif len(values) * 100 < period.days * MIN_COVERAGE_PERCENT:
        reason = (
            f"only {len(values)} of {period.days} days have a usable value,"
            f" and {MIN_COVERAGE_PERCENT}% are needed"
        )
    gap, gap_start = _longest_gap(used, period)
    usable = values if reason is None else []
    # fsum gives the same result for every order of the values.
    mean = math.fsum(usable) / len(usable) if usable else None
    return MeanResult(
        value=mean,
        unit=VARIABLES[inputs.variable].unit,
        reason=reason,
        standard_deviation=_deviation(usable, mean),
        minimum=min(usable, default=None),
        maximum=max(usable, default=None),
        days_expected=period.days,
        days_used=len(values),
        days_missing=missing,
        days_rejected=rejected,
        days_absent=period.days - len(days),
        days_unchecked=unchecked,
        coverage=len(values) / period.days,
        longest_gap_days=gap,
        warnings=[f"No usable value for {gap} days in a row from {gap_start}."]
        if usable and gap > LONG_GAP_DAYS
        else [],
    )


def _longest_gap(used: list[date], period: DatePeriod) -> tuple[int, date]:
    """Return the length and first day of the longest gap, also at the edges of the period."""
    edges = [period.start - _DAY, *sorted(used), period.end]
    gaps = (((after - before).days - 1, before + _DAY) for before, after in pairwise(edges))
    return max(gaps, key=lambda gap: gap[0])


def _deviation(values: list[float], mean: float | None) -> float | None:
    if mean is None or len(values) < 2:
        return None
    return math.sqrt(math.fsum((value - mean) ** 2 for value in values) / (len(values) - 1))
