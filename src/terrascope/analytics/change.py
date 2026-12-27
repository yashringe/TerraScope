"""The observed change over a period, with its uncertainty."""

import math
from datetime import date
from typing import Literal

import numpy as np
import pandas as pd
import pyarrow as pa
from pydantic import BaseModel, Field
from scipy import stats

from terrascope.analytics.monthly import (
    Values,
    anomalies_of,
    daily_values,
    select_months,
    to_monthly,
    to_yearly,
)
from terrascope.analytics.series import (
    PeriodClass,
    SeriesInputs,
    classify_period,
    require_usable,
    variable_of,
    yearly_scale,
)
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import Variable

CONFIDENCE = 0.95
BLOCK_MONTHS = 12
"""Whole years are redrawn, so the similarity of neighbouring months survives."""

RESAMPLES = 1000
MIN_MONTHS = 60
MIN_COVERAGE = 0.80
_PAIRS_AT_ONCE = 4_000_000


class ChangeEstimate(BaseModel):
    """A straight line through monthly anomalies."""

    unit: str = Field(description="Amounts are given for a whole year")
    per_decade: float | None = Field(description="Slope of the line")
    change: float | None = Field(description="Rise or fall of the line over the period")
    change_low: float | None = Field(description="Lower end of the interval for the change")
    change_high: float | None = Field(description="Upper end of the interval for the change")
    confidence: float = CONFIDENCE
    distinguishable_from_zero: bool | None = Field(description="The interval does not contain zero")
    interannual_spread: float | None = Field(
        description="Standard deviation of the years around the line, for comparison"
    )
    period_class: PeriodClass = Field(
        description="short_period: an observed change, and no statement about the climate"
    )
    months_used: int
    months_expected: int
    reason: str | None = Field(description="Why there is no estimate")


class TrendInputs(SeriesInputs):
    """Where to look for a change."""

    operation: Literal["trend_analysis"] = "trend_analysis"
    reference_start: date | None = Field(
        default=None, description="First day of the reference period. Default: the analysed period"
    )
    reference_end: date | None = Field(default=None, description="Day after the last day")
    seed: int = Field(default=1, ge=0, description="Start of the random numbers")

    def reference(self) -> DatePeriod:
        """Return the period that defines what is normal."""
        return DatePeriod(self.reference_start or self.start, self.reference_end or self.end)


class TrendResult(ChangeEstimate):
    """The change at one location."""

    warnings: list[str]


def analyse_trend(inputs: TrendInputs, tables: dict[str, pa.Table]) -> TrendResult:
    """Estimate the change of one variable at one location."""
    variable = variable_of(inputs)
    daily = daily_values(tables["observations"], inputs.location_id, variable)
    period, reference = inputs.period(), inputs.reference()
    widest = DatePeriod(min(period.start, reference.start), max(period.end, reference.end))
    anomalies = anomalies_of(to_monthly(daily, variable, widest), reference)
    estimate = estimate_change(select_months(anomalies, period), variable, inputs.seed)
    return TrendResult(**estimate.model_dump(), warnings=[])


def estimate_change(
    anomalies: Values, variable: Variable, seed: int, resamples: int = RESAMPLES
) -> ChangeEstimate:
    """Fit a Theil-Sen line, and find its uncertainty by redrawing blocks of whole years.

    The usual formula for the uncertainty of a slope assumes that months are independent. They are
    not, so it would promise too much. Here the deviations from the line are cut into blocks,
    redrawn and put together again. The spread of the slopes of these series is the uncertainty.
    """
    scale, unit = yearly_scale(variable)
    reason = _find_reason(anomalies, variable)
    slope = low = high = spread = None
    years = len(anomalies) / 12
    if reason is None:
        time, values = _points(anomalies * scale)
        slope = _median_slope(time, values)
        margin = _margin(time, values - slope * time, seed, resamples)
        low, high = (slope - margin) * years, (slope + margin) * years
        spread = _spread_of_years(anomalies * scale, slope)
    return ChangeEstimate(
        unit=unit,
        per_decade=None if slope is None else slope * 10,
        change=None if slope is None else slope * years,
        change_low=low,
        change_high=high,
        distinguishable_from_zero=None if low is None or high is None else low > 0 or high < 0,
        interannual_spread=spread,
        period_class=classify_period(len(anomalies)),
        months_used=int(anomalies.notna().sum()),
        months_expected=len(anomalies),
        reason=reason,
    )


def slope_per_decade(anomalies: Values, variable: Variable) -> float | None:
    """Return only the slope, or None if too many months are missing."""
    if _find_reason(anomalies, variable) is not None:
        return None
    time, values = _points(anomalies * yearly_scale(variable)[0])
    return _median_slope(time, values) * 10


def _find_reason(anomalies: Values, variable: Variable) -> str | None:
    """Return why there can be no estimate, or None."""
    if reason := require_usable(anomalies, variable.name, MIN_COVERAGE, MIN_MONTHS):
        return reason
    # Without its last year, a series from 2015 to 2026 would silently describe 2015 to 2025.
    for name, year in (("first", anomalies.iloc[:12]), ("last", anomalies.iloc[-12:])):
        if require_usable(year, variable.name, MIN_COVERAGE):
            return f"the {name} twelve months have too few values"
    return None


def _points(anomalies: Values) -> tuple[np.ndarray, np.ndarray]:
    """Return the time in years and the value of each month that has one."""
    present = anomalies.notna().to_numpy()
    return np.arange(len(anomalies))[present] / 12, anomalies.to_numpy()[present]


def _median_slope(time: np.ndarray, values: np.ndarray) -> float:
    return float(_median_slopes(time, values[np.newaxis])[0])


def _median_slopes(time: np.ndarray, series: np.ndarray) -> np.ndarray:
    """Return the median slope between all pairs of points for each row (Theil-Sen).

    A few extreme months hardly move a median, while they can turn a least-squares line.
    """
    first, second = np.triu_indices(len(time), 1)
    distance = time[second] - time[first]
    rows = max(1, _PAIRS_AT_ONCE // len(first))
    return np.concatenate(
        [
            np.median((part[:, second] - part[:, first]) / distance, axis=1)
            for part in np.array_split(series, math.ceil(len(series) / rows))
        ]
    )


def _margin(time: np.ndarray, deviations: np.ndarray, seed: int, resamples: int) -> float:
    """Return half the width of the interval of the slope.

    With 11 years there are only 11 blocks, so the spread is itself uncertain. The t distribution
    accounts for that. Simulations with known slopes are in the tests.
    """
    length = len(deviations)
    blocks = math.ceil(length / BLOCK_MONTHS)
    starts = np.random.default_rng(seed).integers(0, length, (resamples, blocks))
    # A block that reaches the end continues at the beginning, so every month is equally likely.
    positions = (starts[:, :, np.newaxis] + np.arange(BLOCK_MONTHS)) % length
    slopes = _median_slopes(time, deviations[positions.reshape(resamples, -1)[:, :length]])
    error = float(slopes.std(ddof=1)) * math.sqrt(blocks / (blocks - 1))
    return error * float(stats.t.ppf((1 + CONFIDENCE) / 2, blocks - 2))


def _spread_of_years(anomalies: Values, slope: float) -> float | None:
    """Return how much the complete years scatter around the line."""
    line = pd.Series(slope * np.arange(len(anomalies)) / 12, index=anomalies.index)
    years = to_yearly(anomalies - line).dropna()
    return float(years.std(ddof=1)) if len(years) > 2 else None
