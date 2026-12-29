"""How closely two monthly series move together."""

import math
from datetime import date
from typing import Literal, Self
from uuid import UUID

import numpy as np
import pandas as pd
import pyarrow as pa
from pydantic import BaseModel, ConfigDict, Field, model_validator
from scipy import stats

from terrascope.analytics.monthly import (
    Values,
    anomalies_of,
    daily_values,
    in_season,
    months_of,
    to_monthly,
)
from terrascope.analytics.series import (
    count_independent,
    lag_one_correlation,
    require_monthly,
    warnings_about,
)
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import VARIABLES

CONFIDENCE = 0.95
MIN_MONTHS = 36
MIN_INDEPENDENT = 4.0
MAX_LAG = 24


class Series(BaseModel):
    """One of the two series."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version_id: UUID = Field(description="Dataset version with daily values")
    location_id: str = Field(max_length=64, examples=["03164"])
    variable: str = Field(max_length=64, examples=["air_temperature_mean"])

    @model_validator(mode="after")
    def _is_known(self) -> Self:
        require_monthly(self.variable)
        return self


class CorrelationInputs(BaseModel):
    """What to compare."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: Literal["correlation"] = "correlation"
    first: Series
    second: Series
    start: date = Field(description="First day, the first of a month", examples=["1991-01-01"])
    end: date = Field(description="Day after the last day", examples=["2026-01-01"])
    max_lag: int = Field(
        default=0, ge=0, le=MAX_LAG, description="Largest shift of the second series, in months"
    )

    @model_validator(mode="after")
    def _is_meaningful(self) -> Self:
        months_of(DatePeriod(self.start, self.end))
        if self.first == self.second:
            raise ValueError("the two series are the same")
        return self

    def versions(self) -> dict[str, UUID]:
        """Return the dataset versions that the operation reads, by role."""
        return {"first": self.first.version_id, "second": self.second.version_id}


class Coefficient(BaseModel):
    """The correlation for one shift. Positive: the second series follows the first."""

    lag_months: int
    pearson: float
    pearson_low: float
    pearson_high: float
    spearman: float = Field(description="Uses ranks, so single extremes matter less")
    months_used: int
    independent_months: float


class CorrelationResult(BaseModel):
    """An association. It says nothing about what causes what."""

    reason: str | None = Field(description="Why there are no coefficients")
    coefficients: list[Coefficient]
    lags_tested: int
    confidence: float = Field(
        default=CONFIDENCE, description="Holds for all intervals together, however many there are"
    )
    warnings: list[str]


def correlate(inputs: CorrelationInputs, tables: dict[str, pa.Table]) -> CorrelationResult:
    """Correlate the anomalies of two series.

    The seasons are removed first. Otherwise any two temperatures would agree almost perfectly,
    only because both have a summer.
    """
    period = DatePeriod(inputs.start, inputs.end)
    anomalies: list[Values] = []
    for role, series in (("first", inputs.first), ("second", inputs.second)):
        variable = VARIABLES[series.variable]
        daily = daily_values(tables[role], series.location_id, variable)
        monthly = anomalies_of(to_monthly(daily, variable, period), period)
        anomalies.append(in_season(monthly, variable).reindex(monthly.index))
    first, second = anomalies
    lags = range(inputs.max_lag + 1)
    level = 1 - (1 - CONFIDENCE) / len(lags)
    found = [correlate_anomalies(first, second, lag, level) for lag in lags]
    coefficients = [item for item in found if item is not None]
    reason = None
    if len(coefficients) < len(found):
        reason = f"fewer than {MIN_MONTHS} months have a varying value in both series"
    names = {inputs.first.variable, inputs.second.variable}
    warnings = [text for name in sorted(names) for text in warnings_about(name)]
    if inputs.max_lag:
        warnings.append(
            f"{len(lags)} shifts were tested. The largest of many coefficients is often large by"
            " chance, so the intervals are wider than for a single one."
        )
    return CorrelationResult(
        reason=reason,
        coefficients=[] if reason else coefficients,
        lags_tested=len(lags),
        warnings=warnings,
    )


def correlate_anomalies(
    first: Values, second: Values, lag: int = 0, level: float = CONFIDENCE
) -> Coefficient | None:
    """Return the correlation for one shift, or None if too few months have both values."""
    both = pd.DataFrame({"first": first, "second": second.shift(-lag)}).dropna()
    a, b = both["first"].to_numpy(), both["second"].to_numpy()
    if len(both) < MIN_MONTHS or np.ptp(a) == 0 or np.ptp(b) == 0:
        return None
    memory = lag_one_correlation(a) * lag_one_correlation(b)
    independent = max(MIN_INDEPENDENT, count_independent(len(a), memory))
    pearson = float(np.corrcoef(a, b)[0, 1])
    low, high = _interval(pearson, independent, level)
    return Coefficient(
        lag_months=lag,
        pearson=pearson,
        pearson_low=low,
        pearson_high=high,
        spearman=float(np.corrcoef(stats.rankdata(a), stats.rankdata(b))[0, 1]),
        months_used=len(both),
        independent_months=independent,
    )


def _interval(pearson: float, independent: float, level: float) -> tuple[float, float]:
    """Return the interval after Fisher's transformation, which makes the errors symmetric."""
    if abs(pearson) >= 1 - 1e-12:
        return pearson, pearson
    centre = math.atanh(pearson)
    margin = float(stats.norm.ppf((1 + level) / 2)) / math.sqrt(max(independent - 3, 1.0))
    return math.tanh(centre - margin), math.tanh(centre + margin)
