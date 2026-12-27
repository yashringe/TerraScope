"""Descriptive statistics and the course of the year."""

from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest

from terrascope.analytics.describe import (
    SeasonalInputs,
    StatisticsInputs,
    StatisticsResult,
    describe,
    describe_seasons,
)
from tests.unit.test_alignment import series

DAY = pd.Timedelta(days=1)
DAYS = pd.date_range("2011-01-01", "2020-12-31")
REQUEST = {
    "version_id": uuid4(),
    "location_id": "a",
    "start": "2011-01-01",
    "end": "2021-01-01",
}


def table(variable: str, values: Any) -> dict[str, Any]:
    return {"observations": series(variable, "2011-01-01", DAY, list(values))}


def statistics(variable: str, values: Any) -> StatisticsResult:
    inputs = StatisticsInputs.model_validate(REQUEST | {"variable": variable})
    return describe(inputs, table(variable, values))


def test_the_distribution_equals_that_of_numpy() -> None:
    values = np.random.default_rng(1).normal(10, 4, len(DAYS))
    result = statistics("air_temperature_mean", values)
    assert result.mean == pytest.approx(values.mean())
    assert result.standard_deviation == pytest.approx(values.std(ddof=1))
    assert result.quantiles["0.05"] == pytest.approx(np.quantile(values, 0.05))
    assert result.highest is not None
    assert result.highest.value == values.max()
    assert result.highest.day == DAYS[values.argmax()].date()
    assert result.wet_days_per_year is None


def test_the_seasons_do_not_widen_the_interval_of_the_mean() -> None:
    noise = np.random.default_rng(2).normal(0, 1, len(DAYS))
    seasons = 10 * np.sin(np.arange(len(DAYS)) * 2 * np.pi / 365.25)
    flat, seasonal = (
        statistics("air_temperature_mean", values) for values in (noise, noise + seasons)
    )
    for result in (flat, seasonal):
        assert result.mean_low is not None
        assert result.mean_high is not None
    widths = [r.mean_high - r.mean_low for r in (flat, seasonal)]  # type: ignore[operator]
    # Independent days: 1.96 standard errors on both sides.
    assert widths[0] == pytest.approx(2 * 1.96 / np.sqrt(len(DAYS)), rel=0.25)
    assert widths[1] < 2 * widths[0]


def test_most_intervals_contain_the_true_mean() -> None:
    hits = 0
    for seed in range(100):
        months = pd.PeriodIndex(DAYS, freq="M")
        weather = np.random.default_rng(seed).normal(size=132)
        weather = pd.Series(weather).ewm(alpha=0.6).mean().to_numpy()
        values = 5 + weather[(months.year - 2011) * 12 + months.month - 1]
        result = statistics("air_temperature_mean", values)
        assert result.mean_low is not None
        assert result.mean_high is not None
        hits += result.mean_low <= 5 <= result.mean_high
    assert 88 <= hits <= 100


def test_rain_is_given_for_a_year_with_its_wet_days() -> None:
    values = np.where(np.arange(len(DAYS)) % 4 == 0, 8.0, 0.0)
    result = statistics("precipitation_sum", values)
    assert result.mean_unit == "mm per year"
    assert result.mean == pytest.approx(2 * 365.25, rel=0.002)
    assert result.wet_days_per_year == pytest.approx(365.25 / 4, rel=0.002)


def test_too_few_months_give_a_reason() -> None:
    values: list[float | None] = [1.0] * len(DAYS)
    values[: len(DAYS) // 3] = [None] * (len(DAYS) // 3)
    result = statistics("air_temperature_mean", values)
    assert result.reason is not None
    assert "of 120 months" in result.reason
    assert result.mean is None
    assert result.days_used == len(DAYS) - len(DAYS) // 3
    seasonal = SeasonalInputs.model_validate(REQUEST | {"variable": "air_temperature_mean"})
    assert describe_seasons(seasonal, table("air_temperature_mean", values)).months == []


def test_a_winter_consists_of_neighbouring_months() -> None:
    """December counts for the winter of the next year, and seasons of rain are sums."""
    values = np.where(DAYS.month == 12, 2.0, 0.0) * (DAYS.year - 2010)
    inputs = SeasonalInputs.model_validate(REQUEST | {"variable": "precipitation_sum"})
    result = describe_seasons(inputs, table("precipitation_sum", values))
    december = result.months[11]
    assert (december.name, december.years_used) == ("December", 10)
    assert december.mean == pytest.approx(62 * 5.5)
    winter = result.seasons[0]
    # The first winter lacks its December and the last one its January.
    assert (winter.name, winter.years_used) == ("winter", 9)
    assert winter.mean == pytest.approx(62 * 5.0)
    assert winter.spread == pytest.approx(62 * np.std(np.arange(1, 10), ddof=1))
