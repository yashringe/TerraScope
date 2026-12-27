"""Hourly values must be compared with the hours that the station really measured."""

from datetime import date, timedelta
from typing import Any
from uuid import uuid4

import pandas as pd
import pyarrow as pa
import pytest
from pydantic import ValidationError

from terrascope.analytics.align import aggregate_to_windows
from terrascope.analytics.compare import CompareInputs, CompareResult, compare_sources
from terrascope.domain.errors import SchemaError
from terrascope.domain.observations import to_observation_table
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN, PRECIPITATION_SUM

HOUR = pd.Timedelta(hours=1)


def series(
    variable: str, first: str, step: pd.Timedelta, values: list[float | None], **changes: Any
) -> pa.Table:
    start = pd.date_range(first, periods=len(values), freq=step, tz="UTC", unit="us")
    columns = {
        "location_id": "a",
        "variable": variable,
        "interval_start": start,
        "interval_end": start + step,
        "value": pd.Series(values, dtype="float64"),
        "quality": ["missing" if value is None else "ok" for value in values],
        "source_flag": None,
    }
    return to_observation_table(pd.DataFrame(columns | changes))


def rain_windows(days: int) -> pd.DataFrame:
    """The rain of a day falls between 05:50 UTC and 05:50 on the next day, as at DWD."""
    start = pd.date_range("2024-07-01 05:50", periods=days, freq="D", tz="UTC", unit="us")
    return pd.DataFrame({"interval_start": start, "interval_end": start + 24 * HOUR})


def test_rain_counts_for_the_window_of_the_station_and_not_for_the_calendar_day() -> None:
    hourly = [0.0] * 72
    hourly[29] = 5.0  # 2 July, 05:00 to 06:00: still the rain of 1 July
    hourly[30] = 7.0  # 2 July, 06:00 to 07:00: the first hour of the next window
    table = series("precipitation_sum", "2024-07-01 00:00", HOUR, hourly)
    result = aggregate_to_windows(table, rain_windows(2), PRECIPITATION_SUM)
    assert result.tolist() == [5.0, 7.0]


def test_rain_before_the_first_window_is_not_moved_into_it() -> None:
    table = series("precipitation_sum", "2024-07-01 00:00", HOUR, [1.0] * 72)
    result = aggregate_to_windows(table, rain_windows(1), PRECIPITATION_SUM)
    assert result.tolist() == [24.0]


def test_an_hour_belongs_to_the_window_that_holds_most_of_it() -> None:
    windows = rain_windows(2) + pd.Timedelta(minutes=20)  # they start at 06:10
    hourly = [0.0] * 72
    hourly[30] = 7.0  # 2 July, 06:00 to 07:00
    table = series("precipitation_sum", "2024-07-01 00:00", HOUR, hourly)
    assert aggregate_to_windows(table, windows, PRECIPITATION_SUM).tolist() == [0.0, 7.0]


@pytest.mark.parametrize(("missing", "exists"), [(1, True), (2, False)])
def test_a_sum_needs_almost_every_hour(missing: int, exists: bool) -> None:
    values = [None] * missing + [1.0] * (24 - missing)
    table = series("precipitation_sum", "2024-07-01 06:00", HOUR, values)
    result = aggregate_to_windows(table, rain_windows(1), PRECIPITATION_SUM)
    assert result.notna().tolist() == [exists]


@pytest.mark.parametrize(("missing", "exists"), [(4, True), (5, False)])
def test_a_mean_needs_twenty_hours(missing: int, exists: bool) -> None:
    values = [None] * missing + [2.0] * (24 - missing)
    windows = pd.DataFrame(
        {
            "interval_start": pd.to_datetime(["2024-07-01"], utc=True),
            "interval_end": pd.to_datetime(["2024-07-02"], utc=True),
        }
    )
    table = series("air_temperature", "2024-07-01", HOUR, values)
    result = aggregate_to_windows(table, windows, AIR_TEMPERATURE_MEAN)
    assert result.dropna().tolist() == ([2.0] if exists else [])


def test_values_that_are_not_hourly_or_repeated_are_refused() -> None:
    daily = series("precipitation_sum", "2024-07-01", 24 * HOUR, [1.0])
    with pytest.raises(SchemaError, match="not hourly"):
        aggregate_to_windows(daily, rain_windows(1), PRECIPITATION_SUM)
    hourly = series("precipitation_sum", "2024-07-01", HOUR, [1.0])
    with pytest.raises(SchemaError, match="more than one"):
        aggregate_to_windows(pa.concat_tables([hourly] * 2), rain_windows(1), PRECIPITATION_SUM)


def inputs(**changes: Any) -> CompareInputs:
    values = {
        "station_version_id": uuid4(),
        "other_version_id": uuid4(),
        "location_id": "a",
        "variable": "precipitation_sum",
        "start": date(2024, 7, 1),
        "end": date(2024, 7, 11),
    }
    return CompareInputs.model_validate(values | changes)


def compare(station: list[float | None], hourly: list[float | None]) -> CompareResult:
    return compare_sources(
        inputs(),
        {
            "station": series("precipitation_sum", "2024-07-01 05:50", timedelta(days=1), station),
            "other": series("precipitation_sum", "2024-07-01 06:00", HOUR, hourly),
        },
    )


def test_known_differences() -> None:
    hourly = [day / 24 for day in (2.0, 0.0, *[1.0] * 8) for _ in range(24)]
    result = compare([1.0, 2.0, *[1.0] * 8], hourly)
    assert result.station_mean == pytest.approx(1.1)
    assert result.other_mean == pytest.approx(1.0)
    assert result.mean_difference == pytest.approx(-0.1)
    assert result.mean_absolute_difference == pytest.approx(0.3)
    assert result.root_mean_square_difference == pytest.approx(0.5**0.5)
    assert (result.days_compared, result.days_expected, result.coverage) == (10, 10, 1.0)


def test_too_few_common_days_give_a_reason_and_no_numbers() -> None:
    result = compare([None, None, None, *[1.0] * 7], [1.0] * 240)
    assert result.reason is not None
    assert result.mean_difference is None
    assert (result.days_compared, result.days_without_station_value) == (7, 3)
    result = compare([1.0] * 10, [1.0] * 100)
    assert result.reason is not None
    assert result.days_without_other_value == 6


@pytest.mark.parametrize("variable", ["air_temperature", "wind"])
def test_only_daily_variables_can_be_compared(variable: str) -> None:
    with pytest.raises(ValidationError, match="unknown daily variable"):
        inputs(variable=variable)
