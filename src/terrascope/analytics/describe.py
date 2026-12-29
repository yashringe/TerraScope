"""Descriptive statistics of one variable at one location, and its course over the year."""

import math
from datetime import date
from typing import Literal

import pandas as pd
import pyarrow as pa
from pydantic import BaseModel, Field
from scipy import stats

from terrascope.analytics.monthly import (
    Values,
    anomalies_of,
    daily_values,
    to_monthly,
    within,
)
from terrascope.analytics.series import (
    SeriesInputs,
    count_independent,
    lag_one_correlation,
    require_daily,
    require_usable,
    variable_of,
    warnings_about,
    yearly_scale,
)
from terrascope.domain.variables import Variable, VariableKind

CONFIDENCE = 0.95
MIN_COVERAGE = 0.80
WET_DAY_MM = 1.0
DAYS_PER_YEAR = 365.2425
QUANTILES = (0.05, 0.25, 0.5, 0.75, 0.95)

SEASONS = {
    "winter": (12, 1, 2),
    "spring": (3, 4, 5),
    "summer": (6, 7, 8),
    "autumn": (9, 10, 11),
}
"""Meteorological seasons. A winter belongs to the year of its January."""


class StatisticsInputs(SeriesInputs):
    """What to describe."""

    operation: Literal["statistics"] = "statistics"

    def require_variable(self) -> None:
        """Refuse a variable without daily values, because the extremes are those of a day."""
        require_daily(self.variable)


class Extreme(BaseModel):
    """The lowest or highest daily value."""

    value: float
    day: date = Field(description="The first day with this value")


class StatisticsResult(BaseModel):
    """Distribution of the daily values, and their mean with its uncertainty."""

    unit: str
    reason: str | None = Field(description="Why there are no values")
    mean: float | None = Field(description="Of all days. Amounts are given for a whole year")
    mean_unit: str
    mean_low: float | None = Field(description="Lower end of the interval for the mean")
    mean_high: float | None = Field(description="Upper end of the interval for the mean")
    confidence: float = CONFIDENCE
    independent_months: float | None = Field(
        description="What the months are worth after accounting for their similarity"
    )
    standard_deviation: float | None = Field(description="Of the daily values")
    lowest: Extreme | None
    highest: Extreme | None
    quantiles: dict[str, float] = Field(description="Of the daily values, by share below")
    wet_days_per_year: float | None = Field(description="Days with at least 1 mm. Only for rain")
    days_expected: int
    days_used: int
    months_used: int
    months_expected: int
    warnings: list[str]


def describe(inputs: StatisticsInputs, tables: dict[str, pa.Table]) -> StatisticsResult:
    """Describe the daily values of a period."""
    variable = variable_of(inputs)
    period = inputs.period()
    daily = within(daily_values(tables["observations"], inputs.location_id, variable), period)
    monthly = to_monthly(daily, variable, period)
    reason = require_usable(monthly, variable.name, MIN_COVERAGE, 24)
    result = StatisticsResult(
        unit=variable.unit,
        reason=reason,
        mean=None,
        mean_unit=yearly_scale(variable)[1],
        mean_low=None,
        mean_high=None,
        independent_months=None,
        standard_deviation=None,
        lowest=None,
        highest=None,
        quantiles={},
        wet_days_per_year=None,
        days_expected=period.days,
        days_used=len(daily),
        months_used=int(monthly.notna().sum()),
        months_expected=len(monthly),
        warnings=[],
    )
    if reason is not None:
        return result
    is_sum = variable.kind is VariableKind.ACCUMULATION
    mean = float(daily.mean()) * (DAYS_PER_YEAR if is_sum else 1.0)
    # The seasons repeat every year and are no uncertainty, so only the anomalies count.
    margin, independent = _margin_of_mean(anomalies_of(monthly, period).dropna())
    margin *= yearly_scale(variable)[0]
    return result.model_copy(
        update={
            "mean": mean,
            "mean_low": mean - margin,
            "mean_high": mean + margin,
            "independent_months": independent,
            "standard_deviation": float(daily.std(ddof=1)),
            "lowest": _extreme(daily, daily.idxmin()),
            "highest": _extreme(daily, daily.idxmax()),
            "quantiles": {f"{q:g}": float(daily.quantile(q)) for q in QUANTILES},
            "wet_days_per_year": float((daily >= WET_DAY_MM).mean()) * DAYS_PER_YEAR
            if is_sum
            else None,
        }
    )


def _margin_of_mean(anomalies: Values) -> tuple[float, float]:
    """Return half the width of the interval, and the number of independent months."""
    values = anomalies.to_numpy()
    # Twelve normals were taken from the same values, so twelve of them are not free to vary.
    independent = max(2.0, count_independent(len(values), lag_one_correlation(values)))
    error = float(anomalies.std(ddof=12)) / math.sqrt(independent)
    return error * float(stats.t.ppf((1 + CONFIDENCE) / 2, independent - 1)), independent


def _extreme(daily: Values, day: object) -> Extreme:
    moment = pd.Timestamp(str(day))
    return Extreme(value=float(daily[moment]), day=moment.date())


class SeasonalInputs(SeriesInputs):
    """Which course of the year to describe."""

    operation: Literal["seasonal_cycle"] = "seasonal_cycle"


class PartOfYear(BaseModel):
    """One calendar month or season."""

    name: str
    mean: float | None = Field(description="Null if fewer than 80% of the years have a value")
    spread: float | None = Field(description="Standard deviation between the years")
    years_used: int


class SeasonalResult(BaseModel):
    """The usual course of the year."""

    unit: str = Field(description="Amounts are given for the whole month or season")
    reason: str | None
    months: list[PartOfYear]
    seasons: list[PartOfYear]
    years_expected: int
    warnings: list[str]


def describe_seasons(inputs: SeasonalInputs, tables: dict[str, pa.Table]) -> SeasonalResult:
    """Average each calendar month and each season over the years."""
    variable = variable_of(inputs)
    period = inputs.period()
    daily = daily_values(tables["observations"], inputs.location_id, variable)
    monthly = to_monthly(daily, variable, period)
    reason = require_usable(monthly, variable.name, MIN_COVERAGE, 24)
    index = pd.PeriodIndex(monthly.index)
    years = len(monthly) // 12
    months, seasons = [], []
    if reason is None:
        for number in range(1, 13):
            name = pd.Timestamp(2000, number, 1).month_name()
            months.append(_part(name, monthly[index.month == number], years))
        for name, numbers in SEASONS.items():
            inside = monthly[index.month.isin(numbers)]
            of_winter = pd.PeriodIndex(inside.index)
            year = of_winter.year + (of_winter.month == 12)
            seasons.append(_part(name, _combine(inside, year, variable), years))
    return SeasonalResult(
        unit=variable.unit,
        reason=reason,
        months=months,
        seasons=seasons,
        years_expected=years,
        warnings=warnings_about(variable.name),
    )


def _combine(monthly: Values, year: pd.Index, variable: Variable) -> Values:
    """Combine three months into a season. Incomplete ones, also at the edges, are null."""
    grouped = monthly.groupby(year)
    whole = grouped.mean() if variable.kind is VariableKind.STATE else grouped.sum()
    return whole.where(grouped.count() == 3)


def _part(name: str, values: Values, years: int) -> PartOfYear:
    values = values.dropna()
    # The first winter lacks its December, so a season can miss one year without any gap.
    enough = len(values) >= max(2.0, min(years * MIN_COVERAGE, years - 1))
    return PartOfYear(
        name=name,
        mean=float(values.mean()) if enough else None,
        spread=float(values.std(ddof=1)) if enough else None,
        years_used=len(values),
    )
