"""From days to months, and from stations to a region."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from terrascope.analytics.monthly import (
    anomalies_of,
    average_region,
    daily_values,
    months_of,
    normals_of,
    to_monthly,
    to_yearly,
)
from terrascope.domain.errors import SchemaError
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN, PRECIPITATION_SUM, VEGETATION_INDEX
from tests.unit.test_alignment import series

DAY = pd.Timedelta(days=1)
JUNE = DatePeriod(date(2020, 6, 1), date(2020, 7, 1))


def test_a_day_that_starts_the_evening_before_keeps_its_date() -> None:
    table = series("air_temperature_mean", "2020-05-31 23:00", DAY, [1.0, None, 3.0])
    daily = daily_values(table, "a", AIR_TEMPERATURE_MEAN)
    assert [f"{day:%m-%d}" for day in daily.index] == ["06-01", "06-03"]
    assert daily_values(table, "b", AIR_TEMPERATURE_MEAN).empty


def test_rejected_hourly_and_doubled_values_do_not_become_days() -> None:
    values = [1.0, 2.0]
    rejected = series("air_temperature_mean", "2020-06-01", DAY, values, quality=["ok", "rejected"])
    assert len(daily_values(rejected, "a", AIR_TEMPERATURE_MEAN)) == 1
    hourly = series("air_temperature_mean", "2020-06-01", DAY / 24, values)
    with pytest.raises(SchemaError, match="daily"):
        daily_values(hourly, "a", AIR_TEMPERATURE_MEAN)
    start = pd.DatetimeIndex(["2020-06-01", "2020-06-01"], tz="UTC").as_unit("us")
    twice = series(
        "air_temperature_mean",
        "2020-06-01",
        DAY,
        values,
        interval_start=start,
        interval_end=start + DAY,
    )
    with pytest.raises(SchemaError, match="2020-06-01 has more than one"):
        daily_values(twice, "a", AIR_TEMPERATURE_MEAN)


@pytest.mark.parametrize(
    ("days", "temperature", "rain"),
    [(30, 2.0, 60.0), (29, 2.0, 58.0), (24, 2.0, None), (23, None, None)],
)
def test_a_sum_needs_more_days_than_a_mean(
    days: int, temperature: float | None, rain: float | None
) -> None:
    daily = pd.Series(2.0, index=pd.date_range("2020-06-01", periods=days))
    for variable, expected in ((AIR_TEMPERATURE_MEAN, temperature), (PRECIPITATION_SUM, rain)):
        [value] = to_monthly(daily, variable, JUNE)
        assert value == expected if expected is not None else np.isnan(value)


def test_a_period_must_consist_of_whole_months() -> None:
    assert len(months_of(DatePeriod(date(2020, 1, 1), date(2021, 1, 1)))) == 12
    with pytest.raises(ValueError, match="first day of a month"):
        months_of(DatePeriod(date(2020, 1, 1), date(2020, 12, 31)))


def monthly(years: int, start: str = "2001-01") -> "pd.Series[float]":
    """Values that are 100 times the year number plus the calendar month."""
    index = pd.period_range(start, periods=12 * years, freq="M")
    return pd.Series(100.0 * (index.year - 2001) + index.month, index=index)


def test_anomalies_remove_seasons_and_the_level_of_a_station() -> None:
    reference = DatePeriod(date(2001, 1, 1), date(2006, 1, 1))
    values = monthly(6)
    assert normals_of(values, reference).tolist() == [200.0 + month for month in range(1, 13)]
    anomalies = anomalies_of(values, reference)
    assert anomalies.iloc[:12].tolist() == [-200.0] * 12
    assert anomalies.iloc[-12:].tolist() == [300.0] * 12
    pd.testing.assert_series_equal(anomalies_of(values + 7.0, reference), anomalies)


def test_a_normal_needs_four_of_five_years() -> None:
    reference = DatePeriod(date(2001, 1, 1), date(2006, 1, 1))
    values = monthly(5)
    values["2001-01"] = np.nan
    values[["2001-02", "2002-02"]] = np.nan
    normals = normals_of(values, reference)
    assert normals[1] == 251.0
    assert np.isnan(normals[2])


def test_other_stations_replace_a_missing_one_only_up_to_a_fifth_of_the_weight() -> None:
    index = pd.period_range("2020-01", periods=3, freq="M")
    table = pd.DataFrame({"a": [1.0, 1.0, np.nan], "b": [3.0, np.nan, 3.0]}, index=index)
    regional = average_region(table, pd.Series({"b": 0.2, "a": 0.8}))
    assert regional.iloc[0] == pytest.approx(1.4)
    assert regional.iloc[1] == pytest.approx(1.0)
    assert np.isnan(regional.iloc[2])


def test_a_year_needs_all_its_months() -> None:
    values = monthly(2)
    values["2002-05"] = np.nan
    yearly = to_yearly(values)
    assert yearly[2001] == 6.5
    assert np.isnan(yearly[2002])


def test_a_month_weights_each_composite_by_its_days() -> None:
    starts = pd.DatetimeIndex(["2015-01-01", "2015-01-17", "2015-02-02"], tz="UTC").as_unit("us")
    table = series(
        "vegetation_index",
        "2015-01-01",
        16 * DAY,
        [0.2, 0.4, 0.9],
        quality=["ok", "ok", "rejected"],
        interval_start=starts,
        interval_end=starts + 16 * DAY,
    )
    daily = daily_values(table, "a", VEGETATION_INDEX)
    assert len(daily) == 32
    monthly = to_monthly(daily, VEGETATION_INDEX, DatePeriod(date(2015, 1, 1), date(2015, 3, 1)))
    # January has 16 days of the first and 15 of the second. February has only one day.
    assert monthly.iloc[0] == pytest.approx((16 * 0.2 + 15 * 0.4) / 31)
    assert np.isnan(monthly.iloc[1])


@pytest.mark.parametrize(("days", "enough"), [(10, False), (11, True)])
def test_a_third_of_a_month_is_enough_for_a_composite(days: int, enough: bool) -> None:
    index = pd.date_range("2015-07-01", periods=days)
    daily = pd.Series(0.7, index=index)
    july = DatePeriod(date(2015, 7, 1), date(2015, 8, 1))
    assert to_monthly(daily, VEGETATION_INDEX, july).notna().all() == enough
