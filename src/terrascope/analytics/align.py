"""Bringing values of different resolution to the same intervals."""

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc

from terrascope.analytics.monthly import by_day
from terrascope.domain.errors import SchemaError
from terrascope.domain.observations import Quality
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import (
    AIR_TEMPERATURE,
    AIR_TEMPERATURE_MEAN,
    PRECIPITATION_SUM,
    Variable,
    VariableKind,
)

HOURLY_SOURCE = {
    AIR_TEMPERATURE_MEAN.name: AIR_TEMPERATURE,
    PRECIPITATION_SUM.name: PRECIPITATION_SUM,
}
"""Which hourly variable gives which daily one."""

MIN_HOURS = {VariableKind.STATE: 20, VariableKind.ACCUMULATION: 23}
"""80% of a day for a mean and 95% for a sum. A sum with a gap is always too small."""


def aggregate_to_windows(hourly: pa.Table, windows: pd.DataFrame, variable: Variable) -> pd.Series:
    """Average or sum hourly values over the measurement window of each daily value.

    Joining by date would be wrong. German rainfall for 1 July is collected until the morning of
    2 July, so most of a night would be compared with another one.

    Args:
        hourly: Canonical observations of one location.
        windows: ``interval_start`` and ``interval_end`` of each daily value, without overlap.
        variable: The daily variable. Its kind decides between mean and sum.

    Returns:
        One value for each window, and null where too many hours are missing.
    """
    source = HOURLY_SOURCE[variable.name]
    frame = hourly.to_pandas()
    frame = frame[(frame["variable"] == source.name) & frame["value"].notna()]
    hour = pd.Timedelta(hours=1)
    if not (frame["interval_end"] - frame["interval_start"] == hour).all():
        raise SchemaError("the values are not hourly")
    if frame["interval_start"].duplicated().any():
        raise SchemaError("an hour has more than one value")

    windows = windows.sort_values("interval_start")
    starts = pd.DatetimeIndex(windows["interval_start"])
    ends = pd.DatetimeIndex(windows["interval_end"])
    # Windows start at 05:50 and hours at 06:00. An hour belongs where its middle is.
    middle = pd.DatetimeIndex(frame["interval_start"] + hour / 2)
    position = starts.searchsorted(middle, side="right") - 1
    inside = (position >= 0) & (middle < ends[position.clip(min=0)])
    grouped = frame.loc[inside, "value"].groupby(position[inside])
    result = grouped.mean() if variable.kind is VariableKind.STATE else grouped.sum()
    result = result[grouped.count() >= MIN_HOURS[variable.kind]]
    aligned = result.reindex(range(len(windows)))
    return pd.Series(aligned.to_numpy(), index=windows.index, dtype="float64")


def pair_daily_values(
    station: pa.Table, other: pa.Table, location_id: str, variable: Variable, period: DatePeriod
) -> pd.DataFrame:
    """Return each usable daily value of a station beside the one of an hourly source.

    Returns:
        The columns ``station`` and ``other``, indexed by day. ``other`` is null where the hourly
        source lacks too many hours of the station's measurement window.
    """
    frame = station.filter(
        (pc.field("location_id") == location_id) & (pc.field("variable") == variable.name)
    ).to_pandas()
    frame = frame[frame["value"].notna() & (frame["quality"] != Quality.REJECTED)]
    days = (frame["interval_start"] + pd.Timedelta(hours=12)).dt.date
    frame = frame[(days >= period.start) & (days < period.end)]
    hourly = other.filter(pc.field("location_id") == location_id)
    aligned = aggregate_to_windows(hourly, frame, variable)
    return pd.DataFrame(
        {
            "station": by_day(frame["interval_start"], frame["value"]),
            "other": by_day(frame["interval_start"], aligned),
        }
    )
