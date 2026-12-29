"""Every fault that is put into a file must be counted, and nothing else."""

from datetime import date

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from terrascope.analytics.quality import VariableQuality, check_quality
from terrascope.domain.observations import OBSERVATION_SCHEMA
from terrascope.domain.periods import DatePeriod, composites_of

PERIOD = DatePeriod(date(2020, 1, 1), date(2021, 1, 1))
DAYS = 366


def clean(variable: str = "air_temperature_mean", hours: int = 24, first: str = "") -> pd.DataFrame:
    """Return synthetic values without any fault."""
    begin = first or ("2019-12-31 23:00" if hours == 24 else "2020-01-01")
    start = pd.date_range(begin, periods=DAYS * 24 // hours, freq=f"{hours}h", tz="UTC", unit="us")
    values = np.random.default_rng(1).normal(10, 5, len(start))
    return pd.DataFrame(
        {
            "location_id": "a",
            "variable": variable,
            "interval_start": start,
            "interval_end": start + pd.Timedelta(hours=hours),
            "value": np.abs(values) if variable == "precipitation_sum" else values,
            "quality": "ok",
            "source_flag": "QN_4=10",
        }
    )


def check(frame: pd.DataFrame) -> VariableQuality:
    table = pa.Table.from_pandas(frame, schema=OBSERVATION_SCHEMA, preserve_index=False)
    [found] = check_quality(table, PERIOD).variables
    return found


def test_a_clean_file_has_no_findings() -> None:
    found = check(clean())
    assert (found.expected, found.with_value, found.completeness) == (DAYS, DAYS, 1.0)
    assert found.missing == found.absent == found.duplicates == found.outside_period == 0
    assert found.out_of_range == found.repeated == found.gaps == 0
    assert found.longest_gap is None


def test_every_injected_fault_is_counted(tmp_path: object) -> None:
    frame = clean()
    frame.loc[[10, 11, 12, 200], ["value", "quality"]] = [None, "missing"]
    frame.loc[[30, 40, 50], "value"] = [99.0, -273.15, 45.1]
    frame.loc[100:106, "value"] = 7.5
    frame.loc[300, "source_flag"] = "QN_4=1"
    absent = frame.index.isin([60, 61, 62, 63, 250])
    outside = frame.iloc[[0]].assign(
        interval_start=pd.Timestamp("2021-01-01 23:00", tz="UTC"),
        interval_end=pd.Timestamp("2021-01-02 23:00", tz="UTC"),
    )
    damaged = pd.concat([frame[~absent], frame.iloc[[70, 71]], frame.iloc[[70]], outside])
    damaged = damaged.sample(frac=1, random_state=1)
    path = f"{tmp_path}/damaged.parquet"
    pq.write_table(
        pa.Table.from_pandas(damaged, schema=OBSERVATION_SCHEMA, preserve_index=False), path
    )

    [found] = check_quality(pq.read_table(path), PERIOD).variables
    assert found.missing == 4
    assert found.absent == 5
    assert found.duplicates == 3
    assert found.outside_period == 1
    assert found.out_of_range == 3
    assert {example.value for example in found.out_of_range_examples} == {99.0, -273.15, 45.1}
    assert (found.repeated, found.longest_repetition) == (7, 7)
    assert found.gaps == 4
    assert found.longest_gap is not None
    assert found.longest_gap.intervals == 4
    assert found.longest_gap.start.date() == date(2020, 3, 1)
    assert found.source_flags["QN_4=1"] == 1
    assert found.by_quality["missing"] == 4
    assert found.with_value + found.missing + found.absent == found.expected == DAYS
    assert found.rows == len(damaged)


def test_a_repeated_row_cannot_hide_a_value() -> None:
    frame = clean()
    empty = frame.iloc[[5]].assign(value=None, quality="missing")
    found = check(pd.concat([empty, frame]))
    assert (found.missing, found.duplicates, found.with_value) == (0, 1, DAYS)


@pytest.mark.parametrize(("repeated", "count"), [(4, 0), (5, 5)])
def test_only_long_repetitions_are_conspicuous(repeated: int, count: int) -> None:
    frame = clean()
    frame.loc[20 : 20 + repeated - 1, "value"] = 3.0
    assert check(frame).repeated == count


def test_dry_weeks_are_no_fault() -> None:
    frame = clean("precipitation_sum", first="2020-01-01 05:50")
    frame.loc[20:50, "value"] = 0.0
    frame.loc[60:70, "value"] = 2.0
    frame.loc[80, "value"] = -0.1
    found = check(frame)
    assert (found.repeated, found.out_of_range) == (11, 1)


def test_hourly_values_are_counted_by_hour() -> None:
    frame = clean("air_temperature", hours=1)
    frame.loc[100:123, "value"] = 1.0
    found = check(frame.drop(index=[5, 6]))
    assert (found.expected, found.absent, found.interval_hours) == (DAYS * 24, 2, 1.0)
    assert found.repeated == 24


def test_places_and_variables_are_examined_separately() -> None:
    other = clean("precipitation_sum").assign(location_id="b").iloc[:100]
    table = pa.Table.from_pandas(
        pd.concat([clean(), other]), schema=OBSERVATION_SCHEMA, preserve_index=False
    )
    first, second = check_quality(table, PERIOD).variables
    assert (first.location_id, first.absent) == ("a", 0)
    assert (second.location_id, second.absent) == ("b", DAYS - 100)


@pytest.mark.parametrize(("first", "expected"), [(1, 69), (9, 68)])
def test_the_short_composite_at_the_end_of_a_year_is_no_fault(first: int, expected: int) -> None:
    period = DatePeriod(date(2018, 1, 1), date(2021, 1, 1))
    composites = composites_of(period, 16, first)
    frame = pd.DataFrame(
        {
            "location_id": "a",
            "variable": "vegetation_index",
            "interval_start": pd.to_datetime([c.start for c in composites], utc=True).as_unit("us"),
            "interval_end": pd.to_datetime([c.end for c in composites], utc=True).as_unit("us"),
            "value": np.linspace(0.3, 0.8, len(composites)),
            "quality": "ok",
            "source_flag": None,
        }
    )
    table = pa.Table.from_pandas(frame.drop(index=[50]), OBSERVATION_SCHEMA, preserve_index=False)
    [found] = check_quality(table, period).variables
    assert (found.expected, found.absent, found.duplicates, found.outside_period) == (
        expected,
        1,
        0,
        0,
    )
    assert found.longest_gap is not None
    assert found.longest_gap.start.date() == composites[50].start
