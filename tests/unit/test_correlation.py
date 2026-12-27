"""Two series must not look related only because both have a summer."""

from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError
from scipy import signal, stats

from terrascope.analytics.correlation import (
    CorrelationInputs,
    correlate,
    correlate_anomalies,
)
from tests.unit.test_alignment import series

DAY = pd.Timedelta(days=1)


def months(values: np.ndarray) -> "pd.Series[float]":
    return pd.Series(values, index=pd.period_range("2001-01", periods=len(values), freq="M"))


def test_the_coefficients_equal_those_of_scipy() -> None:
    random = np.random.default_rng(1)
    a = random.normal(size=120)
    b = 0.5 * a + random.normal(size=120)
    result = correlate_anomalies(months(a), months(b))
    assert result is not None
    assert result.pearson == pytest.approx(stats.pearsonr(a, b).statistic)
    assert result.spearman == pytest.approx(stats.spearmanr(a, b).statistic)
    expected = stats.pearsonr(a, b).confidence_interval()
    assert result.independent_months == pytest.approx(120, rel=0.05)
    assert result.pearson_low == pytest.approx(expected.low, abs=0.01)
    assert result.pearson_high == pytest.approx(expected.high, abs=0.01)


def test_series_with_memory_do_not_look_related_more_often_than_promised() -> None:
    def alarm(seed: int, *, corrected: bool) -> bool:
        noise = np.random.default_rng(seed).normal(size=(2, 220))
        a, b = signal.lfilter([1], [1, -0.8], noise, axis=1)[:, 100:]
        if not corrected:
            return bool(stats.pearsonr(a, b).pvalue < 0.05)
        result = correlate_anomalies(months(a), months(b))
        assert result is not None
        return not result.pearson_low <= 0 <= result.pearson_high

    assert sum(alarm(seed, corrected=False) for seed in range(300)) > 60
    assert sum(alarm(seed, corrected=True) for seed in range(300)) < 30


def request(**changes: Any) -> CorrelationInputs:
    one = {"version_id": uuid4(), "location_id": "a", "variable": "air_temperature_mean"}
    values = {
        "first": one,
        "second": one | {"version_id": uuid4()},
        "start": "2001-01-01",
        "end": "2011-01-01",
    }
    return CorrelationInputs.model_validate(values | changes)


def daily(monthly: np.ndarray) -> Any:
    """Days that are constant within a month, with a strong season."""
    days = pd.date_range("2001-01-01", "2010-12-31")
    position = (days.year - 2001) * 12 + days.month - 1
    seasons = 10 * np.sin(days.month / 12 * 2 * np.pi)
    values = (monthly[position] + seasons).tolist()
    return series("air_temperature_mean", "2001-01-01", DAY, values)


def test_a_common_summer_is_no_relation() -> None:
    noise = np.random.default_rng(3).normal(size=(2, 120))
    result = correlate(request(), {"first": daily(noise[0]), "second": daily(noise[1])})
    [item] = result.coefficients
    assert abs(item.pearson) < 0.2
    assert item.pearson_low < 0 < item.pearson_high


def test_a_delay_is_found_at_the_right_shift() -> None:
    noise = np.random.default_rng(4).normal(size=123)
    tables = {"first": daily(noise[3:]), "second": daily(noise[:120])}
    result = correlate(request(max_lag=6), tables)
    assert result.lags_tested == 7
    best = max(result.coefficients, key=lambda item: item.pearson)
    assert best.lag_months == 3
    assert best.pearson > 0.95
    assert best.months_used == 117
    assert "7 shifts were tested" in result.warnings[0]
    [single] = correlate(request(), tables).coefficients
    # More shifts mean more chances, so each interval must be wider.
    assert single.pearson_high - single.pearson_low < (
        result.coefficients[0].pearson_high - result.coefficients[0].pearson_low
    )


def test_a_constant_or_short_series_has_no_correlation() -> None:
    noise = months(np.random.default_rng(5).normal(size=120))
    assert correlate_anomalies(noise, noise * 0) is None
    assert correlate_anomalies(noise[:35], noise[:35]) is None
    same = correlate_anomalies(noise, noise)
    assert same is not None
    assert (same.pearson_low, same.pearson_high) == pytest.approx((1.0, 1.0))
    constant = daily(np.zeros(120))
    result = correlate(request(), {"first": constant, "second": constant})
    assert result.coefficients == []
    assert result.reason is not None


def test_a_series_is_not_compared_with_itself() -> None:
    one = {"version_id": str(uuid4()), "location_id": "a", "variable": "precipitation_sum"}
    with pytest.raises(ValidationError, match="are the same"):
        request(first=one, second=one)
