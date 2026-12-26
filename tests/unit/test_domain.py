from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from terrascope.domain.errors import SchemaError
from terrascope.domain.observations import OBSERVATION_SCHEMA, to_observation_table
from terrascope.domain.periods import DailyWindow, DatePeriod


def valid_frame() -> pd.DataFrame:
    start = pd.to_datetime(["2020-01-01", "2020-01-02"], utc=True)
    return pd.DataFrame(
        {
            "location_id": "00123",
            "variable": "precipitation_sum",
            "interval_start": start,
            "interval_end": start + timedelta(days=1),
            "value": [1.5, np.nan],
            "quality": ["ok", "missing"],
            "source_flag": ["QN_4=10", None],
        }
    )


def test_period_includes_start_but_not_end() -> None:
    period = DatePeriod(date(2020, 1, 1), date(2020, 1, 3))
    assert date(2020, 1, 1) in period
    assert date(2020, 1, 3) not in period
    assert period.days == 2


def test_empty_period_is_rejected() -> None:
    with pytest.raises(ValueError, match="must be before"):
        DatePeriod(date(2020, 1, 1), date(2020, 1, 1))


def test_window_of_a_day_or_more_is_rejected() -> None:
    with pytest.raises(ValueError, match="shorter than one day"):
        DailyWindow(timedelta(hours=24))


def test_valid_table_has_canonical_schema_and_keeps_missing_rows() -> None:
    table = to_observation_table(valid_frame())
    assert table.schema.equals(OBSERVATION_SCHEMA, check_metadata=True)
    assert table["value"].to_pylist() == [1.5, None]


def test_column_order_does_not_matter() -> None:
    frame = valid_frame()
    assert to_observation_table(frame[frame.columns[::-1]]).equals(to_observation_table(frame))


def test_implausible_values_are_not_a_schema_error() -> None:
    frame = valid_frame()
    frame.loc[0, "value"] = -50.0
    assert to_observation_table(frame).num_rows == 2


@pytest.mark.parametrize(
    ("column", "value", "message"),
    [
        ("location_id", None, "null values"),
        ("variable", "wind", "unknown variables"),
        ("quality", "good", "unknown quality"),
        ("quality", "missing", "null exactly when"),
        ("value", np.inf, "finite"),
        ("value", np.nan, "null exactly when"),
        ("interval_end", pd.Timestamp("2019-12-31", tz="UTC"), "must end after"),
    ],
)
def test_inconsistent_rows_are_rejected(column: str, value: object, message: str) -> None:
    frame = valid_frame()
    frame.loc[0, column] = value
    with pytest.raises(SchemaError, match=message):
        to_observation_table(frame)


def test_wrong_columns_are_rejected() -> None:
    with pytest.raises(SchemaError, match=r"missing \['value'\], unexpected \['val'\]"):
        to_observation_table(valid_frame().rename(columns={"value": "val"}))


@pytest.mark.parametrize("timezone", [None, "Europe/Berlin"])
def test_timestamps_must_be_utc(timezone: str | None) -> None:
    frame = valid_frame()
    frame["interval_start"] = frame["interval_start"].dt.tz_convert(timezone)
    with pytest.raises(SchemaError, match="must be a UTC timestamp"):
        to_observation_table(frame)


def test_text_in_a_number_column_is_rejected() -> None:
    frame = valid_frame()
    frame["location_id"] = 123
    with pytest.raises(SchemaError):
        to_observation_table(frame)
