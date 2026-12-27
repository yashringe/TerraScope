import csv
import io
import statistics
import zipfile
from datetime import date
from typing import Any
from uuid import uuid4

import pandas as pd
import pyarrow as pa
import pytest
from pydantic import ValidationError

from terrascope.analytics.mean import MeanInputs, MeanResult, calculate_mean
from terrascope.domain.errors import SchemaError
from terrascope.domain.observations import to_observation_table
from terrascope.domain.periods import DatePeriod
from terrascope.providers.dwd.parser import parse_archive
from terrascope.services.analysis import find_warnings


def inputs(**changes: Any) -> MeanInputs:
    values = {
        "version_id": uuid4(),
        "location_id": "a",
        "variable": "air_temperature_mean",
        "start": "2020-01-01",
        "end": "2020-01-11",
    }
    return MeanInputs.model_validate(values | changes)


def observations(
    values: list[float | None], quality: str | list[str] = "ok", **changes: Any
) -> pa.Table:
    """Daily temperatures from 1 January 2020. As at DWD, each day starts at 23:00 UTC before."""
    start = pd.date_range("2019-12-31 23:00", periods=len(values), freq="D", tz="UTC", unit="us")
    if isinstance(quality, str):
        quality = ["missing" if value is None else quality for value in values]
    columns = {
        "location_id": "a",
        "variable": "air_temperature_mean",
        "interval_start": start,
        "interval_end": start + pd.Timedelta(days=1),
        "value": pd.Series(values, dtype="float64"),
        "quality": quality,
        "source_flag": None,
    }
    return to_observation_table(pd.DataFrame(columns | changes))


def calculate(inputs: MeanInputs, table: pa.Table) -> MeanResult:
    return calculate_mean(inputs, {"observations": table})


def counts(result: MeanResult) -> tuple[int, int, int, int]:
    return result.days_used, result.days_missing, result.days_rejected, result.days_absent


def test_known_values() -> None:
    result = calculate(inputs(end="2020-01-05"), observations([1.0, 2.0, 3.0, 6.0, 99.0]))
    assert result.value == 3.0
    assert result.standard_deviation == pytest.approx((14 / 3) ** 0.5)
    assert (result.minimum, result.maximum) == (1.0, 6.0)
    assert result.unit == "degC"
    assert counts(result) == (4, 0, 0, 0)
    assert result.coverage == 1.0


def test_the_mean_of_real_data_matches_an_independent_calculation(
    historical_sample: bytes,
) -> None:
    """The expected value comes from the source file, read without any TerraScope code."""
    with zipfile.ZipFile(io.BytesIO(historical_sample)) as archive:
        name = next(name for name in archive.namelist() if name.startswith("produkt"))
        rows = list(csv.reader(archive.read(name).decode("latin-1").splitlines(), delimiter=";"))
    header = [cell.strip() for cell in rows[0]]
    day, value = header.index("MESS_DATUM"), header.index("TMK")
    values = [float(row[value]) for row in rows[1:] if "20250701" <= row[day].strip() < "20260101"]
    assert len(values) == 184
    assert -999 not in values

    period = DatePeriod(date(1991, 1, 1), date(2100, 1, 1))
    table = parse_archive(historical_sample, "03164", period).observations
    result = calculate(inputs(location_id="03164", start="2025-07-01", end="2026-01-01"), table)
    assert result.value == pytest.approx(statistics.fmean(values), rel=1e-12)


@pytest.mark.parametrize(("used", "has_value"), [(8, True), (7, False)])
def test_eighty_percent_of_the_days_are_needed(used: int, has_value: bool) -> None:
    result = calculate(inputs(), observations([5.0] * used + [None] * (10 - used)))
    assert (result.value is not None) is has_value
    assert (result.reason is None) is has_value
    assert counts(result) == (used, 10 - used, 0, 0)


def test_days_without_a_row_count_as_gaps() -> None:
    result = calculate(inputs(), observations([5.0] * 7))
    assert result.value is None
    assert result.reason == "only 7 of 10 days have a usable value, and 80% are needed"
    assert counts(result) == (7, 0, 0, 3)


def test_rejected_values_are_excluded_and_unchecked_ones_are_counted() -> None:
    quality = ["rejected"] + ["unchecked"] * 3 + ["suspect"] * 6
    result = calculate(inputs(), observations([500.0] + [1.0] * 9, quality=quality))
    assert result.value == 1.0
    assert counts(result) == (9, 0, 1, 0)
    assert result.days_unchecked == 3


@pytest.mark.parametrize(
    ("gap", "first_day"),
    [(range(40, 72), "2020-02-10"), (range(32), "2020-01-01"), (range(168, 200), "2020-06-17")],
)
def test_a_long_gap_is_reported_even_if_enough_days_remain(gap: range, first_day: str) -> None:
    period = inputs(end="2020-07-19")
    values = [None if day in gap else 1.0 for day in range(200)]
    result = calculate(period, observations(values))
    assert result.value == 1.0
    assert result.longest_gap_days == 32
    assert result.warnings == [f"No usable value for 32 days in a row from {first_day}."]

    values[gap[0]] = 1.0
    shorter = calculate(period, observations(values))
    assert (shorter.longest_gap_days, shorter.warnings) == (31, [])


def test_an_unknown_location_is_named() -> None:
    result = calculate(inputs(location_id="b"), observations([1.0] * 10))
    assert result.value is None
    assert result.reason == "the version has no air_temperature_mean for location b"


def test_the_order_of_the_rows_does_not_matter() -> None:
    table = observations([0.1, 0.7, -1e15, 1e15, 0.3, 0.2, 0.9, 1.1, 0.4, 0.6])
    backwards = table.take(pa.array(range(9, -1, -1)))
    assert calculate(inputs(), table) == calculate(inputs(), backwards)


def test_a_single_day_has_no_spread() -> None:
    result = calculate(inputs(end="2020-01-02"), observations([4.0]))
    assert (result.value, result.standard_deviation) == (4.0, None)


def test_values_that_are_not_daily_or_not_unique_are_refused() -> None:
    table = observations([1.0] * 10)
    with pytest.raises(SchemaError, match="more than one"):
        calculate(inputs(), pa.concat_tables([table, table]))
    start = pd.date_range("2020-01-01", periods=10, freq="h", tz="UTC", unit="us")
    hourly = observations(
        [1.0] * 10, interval_start=start, interval_end=start + pd.Timedelta(hours=1)
    )
    with pytest.raises(SchemaError, match="daily"):
        calculate(inputs(), hourly)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"variable": "precipitation_sum"}, "summed and not averaged"),
        ({"variable": "happiness"}, "unknown variable"),
        ({"end": "2020-01-01"}, "must be before"),
        ({"extra": 1}, "Extra inputs"),
    ],
)
def test_meaningless_requests_are_refused(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        inputs(**change)


def test_changes_at_the_station_within_the_period_are_named() -> None:
    def regime(first_day: str, method: str, variable: str = "air_temperature_mean") -> Any:
        return {"variable": variable, "first_day": first_day, "last_day": None, "method": method}

    def place(first_day: str, elevation: float) -> Any:
        return {
            "first_day": first_day,
            "last_day": None,
            "latitude": 50.0,
            "longitude": 8.0,
            "elevation_m": elevation,
        }

    historical = {
        "regimes": [
            regime("1950-01-01", "a"),
            regime("2000-08-01", "b"),
            regime("2003-01-01", "x", "precipitation_sum"),
        ],
        "location_history": [place("1950-01-01", 200.0), place("2005-06-01", 187.0)],
    }
    recent = {"regimes": [regime("2010-01-01", "b")], "location_history": []}
    summary = {"sources": [historical, recent]}
    name = "air_temperature_mean"
    assert find_warnings(name, DatePeriod(date(1991, 1, 1), date(2021, 1, 1)), summary) == [
        "The provider changed how it determines air_temperature_mean on 2000-08-01.",
        "The station moved on 2005-06-01.",
    ]
    # A change on the first day leaves only one method inside the period.
    assert find_warnings(name, DatePeriod(date(2005, 6, 1), date(2021, 1, 1)), summary) == []
