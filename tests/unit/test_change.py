"""The change must be found where one was planted, and the interval must be honest."""

from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError
from scipy import signal, stats
from statsmodels.tsa.stattools import acf

from terrascope.analytics.change import (
    TrendInputs,
    analyse_trend,
    estimate_change,
    slope_per_decade,
)
from terrascope.analytics.series import count_independent, lag_one_correlation
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN, PRECIPITATION_SUM, VEGETATION_INDEX
from tests.unit.test_alignment import series

DAY = pd.Timedelta(days=1)


def noisy(per_decade: float, seed: int, years: int = 11, memory: float = 0.3) -> "pd.Series[float]":
    """A line plus weather that remembers part of the month before."""
    months = 12 * years
    weather = np.random.default_rng(seed).normal(size=months + 100)
    weather = signal.lfilter([1], [1, -memory], weather)[100:]
    index = pd.period_range("2015-01", periods=months, freq="M")
    return pd.Series(per_decade * np.arange(months) / 120 + weather, index=index)


def test_an_exact_line_is_recovered_despite_gaps() -> None:
    line = pd.Series(
        np.arange(132) * 0.5 / 120, index=pd.period_range("2015-01", periods=132, freq="M")
    )
    line.iloc[[20, 21, 22, 70]] = np.nan
    result = estimate_change(line, AIR_TEMPERATURE_MEAN, seed=1)
    assert result.per_decade == pytest.approx(0.5)
    assert result.change == pytest.approx(0.55)
    assert result.change_low == pytest.approx(0.55)
    assert result.interannual_spread == pytest.approx(0.0, abs=1e-12)
    assert result.months_used == 128
    assert result.period_class == "short_period"


def test_the_slope_equals_that_of_scipy() -> None:
    values = noisy(0.8, seed=5)
    values.iloc[[3, 50, 51]] = np.nan
    present = values.notna().to_numpy()
    time = np.arange(len(values))[present] / 12
    expected = stats.theilslopes(values.to_numpy()[present], time).slope * 10
    assert slope_per_decade(values, AIR_TEMPERATURE_MEAN) == pytest.approx(expected, rel=1e-12)


@pytest.mark.parametrize(("per_decade", "clear"), [(9.0, True), (-9.0, True), (0.0, False)])
def test_only_a_large_rise_or_fall_is_clear(per_decade: float, clear: bool) -> None:
    result = estimate_change(noisy(per_decade, seed=1), AIR_TEMPERATURE_MEAN, 1, resamples=100)
    assert result.distinguishable_from_zero is clear


def test_rain_is_given_for_a_whole_year() -> None:
    values = noisy(1.0, seed=2)
    one = estimate_change(values, AIR_TEMPERATURE_MEAN, seed=1)
    twelve = estimate_change(values, PRECIPITATION_SUM, seed=1)
    assert (one.unit, twelve.unit) == ("degC", "mm per year")
    for name in ("change", "change_low", "change_high", "interannual_spread"):
        assert getattr(twelve, name) == pytest.approx(12 * getattr(one, name))


def test_one_extreme_month_hardly_moves_the_result() -> None:
    values = noisy(0.5, seed=3)
    before = slope_per_decade(values, AIR_TEMPERATURE_MEAN)
    values.iloc[-1] = 500.0
    after = slope_per_decade(values, AIR_TEMPERATURE_MEAN)
    assert before is not None
    assert after == pytest.approx(before, abs=0.2)


def test_later_dates_and_another_level_change_nothing() -> None:
    values = noisy(0.5, seed=4)
    moved = pd.Series(
        values.to_numpy() + 100, index=pd.period_range("1950-01", periods=132, freq="M")
    )
    first, second = (estimate_change(v, AIR_TEMPERATURE_MEAN, seed=1) for v in (values, moved))
    assert first.change == pytest.approx(second.change)
    assert first.change_low == pytest.approx(second.change_low)


def test_most_intervals_contain_the_true_change() -> None:
    """The measured share is about 92%. With 100 series, 85 leaves room for chance."""
    hits = 0
    for seed in range(100):
        result = estimate_change(noisy(1.0, seed), AIR_TEMPERATURE_MEAN, seed, resamples=150)
        assert result.change_low is not None
        assert result.change_high is not None
        hits += result.change_low <= 1.1 <= result.change_high
    assert 85 <= hits <= 99


def test_the_growing_season_decides_alone_about_the_vegetation() -> None:
    line = noisy(0.05, seed=1) * 0 + np.arange(132) * 0.05 / 120
    winter = ~pd.PeriodIndex(line.index).month.isin(range(4, 11))
    line[winter] = np.random.default_rng(1).normal(size=winter.sum())
    line.iloc[[0, 1, 11]] = np.nan
    result = estimate_change(line, VEGETATION_INDEX, seed=1)
    assert result.change == pytest.approx(0.055)
    assert result.change_low == pytest.approx(0.055)
    assert result.interannual_spread == pytest.approx(0.0, abs=1e-12)
    assert (result.months_used, result.months_expected, result.months_per_year) == (77, 77, 7)
    line["2025-08":"2025-10"] = np.nan
    assert "last twelve months" in (estimate_change(line, VEGETATION_INDEX, seed=1).reason or "")


def test_most_intervals_of_a_season_contain_the_true_change() -> None:
    hits = 0
    for seed in range(100):
        result = estimate_change(noisy(1.0, seed), VEGETATION_INDEX, seed, resamples=150)
        assert result.change_low is not None
        assert result.change_high is not None
        hits += result.change_low <= 1.1 <= result.change_high
    assert 85 <= hits <= 99


def test_the_interval_grows_with_the_memory_of_the_weather() -> None:
    def width(memory: float) -> float:
        widths = []
        for seed in range(8):
            values = noisy(0.0, seed, memory=memory)
            result = estimate_change(values / values.std(), AIR_TEMPERATURE_MEAN, 1, resamples=150)
            assert result.change_high is not None
            assert result.change_low is not None
            widths.append(result.change_high - result.change_low)
        return float(np.mean(widths))

    assert width(0.7) > 1.3 * width(0.0)


@pytest.mark.parametrize(
    ("missing", "reason"),
    [
        (slice(20, 50), "102 of 132 months"),
        (slice(0, 5), "first twelve months"),
        (slice(-5, None), "last twelve months"),
    ],
)
def test_missing_months_give_a_reason_instead_of_a_number(missing: slice, reason: str) -> None:
    values = noisy(1.0, seed=1)
    values.iloc[missing] = np.nan
    result = estimate_change(values, AIR_TEMPERATURE_MEAN, seed=1)
    assert result.change is None
    assert result.distinguishable_from_zero is None
    assert result.reason is not None
    assert reason in result.reason
    assert slope_per_decade(values, AIR_TEMPERATURE_MEAN) is None


def test_four_years_are_too_few_and_thirty_are_long() -> None:
    short = estimate_change(noisy(1.0, 1, years=4), AIR_TEMPERATURE_MEAN, seed=1)
    assert short.reason == "only 48 months have a value, and 60 are needed"
    long = estimate_change(noisy(1.0, 1, years=30), AIR_TEMPERATURE_MEAN, 1, resamples=20)
    assert long.period_class == "long_period"


def test_the_memory_of_a_series_equals_that_of_statsmodels() -> None:
    values = noisy(0.0, seed=9, memory=0.6).to_numpy()
    assert lag_one_correlation(values) == pytest.approx(acf(values, nlags=1)[1])
    assert count_independent(100, 0.6) == pytest.approx(25)
    # A series that swings back every month must not count for more than its length.
    assert count_independent(100, -0.6) == 100


def inputs(**changes: Any) -> TrendInputs:
    values = {
        "version_id": uuid4(),
        "location_id": "a",
        "variable": "air_temperature_mean",
        "start": "2015-01-01",
        "end": "2021-01-01",
    }
    return TrendInputs.model_validate(values | changes)


def test_a_station_is_analysed_from_its_daily_values() -> None:
    days = pd.date_range("2015-01-01", "2020-12-31")
    seasons = 10 * np.sin(np.arange(len(days)) * 2 * np.pi / 365.25)
    values = seasons + np.arange(len(days)) / 3652.5
    table = series("air_temperature_mean", "2015-01-01", DAY, values.tolist())
    result = analyse_trend(inputs(), {"observations": table})
    assert result.per_decade == pytest.approx(1.0, abs=0.05)
    assert result.distinguishable_from_zero
    other = analyse_trend(
        inputs(reference_start="2015-01-01", reference_end="2018-01-01"), {"observations": table}
    )
    assert other.per_decade == pytest.approx(1.0, abs=0.1)


@pytest.mark.parametrize(
    "changes", [{"start": "2015-01-02"}, {"variable": "air_temperature"}, {"end": "2015-01-01"}]
)
def test_impossible_requests_are_refused(changes: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        inputs(**changes)
