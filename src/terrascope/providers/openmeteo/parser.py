"""Parser for the JSON answers of Open-Meteo's historical API.

Two properties of the source decide the design:

* The two variables describe different spans. Temperature is the value at the stated moment, and
  rainfall is the sum of the hour before it.
* A value that does not exist yet is null, but the hour is listed. Such hours stay in the table.
"""

import json
from datetime import UTC, datetime, time, timedelta
from typing import Any

import pandas as pd
import pyarrow as pa

from terrascope.domain.errors import ParseError
from terrascope.domain.observations import Quality, to_observation_table
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE, PRECIPITATION_SUM

TEMPERATURE = "temperature_2m_era5_land"
PRECIPITATION = "precipitation_era5"

_COLUMNS = (
    # source column, unit, variable, start of the interval relative to the stated time
    (TEMPERATURE, "°C", AIR_TEMPERATURE.name, timedelta(0)),
    (PRECIPITATION, "mm", PRECIPITATION_SUM.name, timedelta(hours=-1)),
)


def parse_answer(content: bytes, location_id: str, period: DatePeriod) -> pa.Table:
    """Convert one answer to canonical hourly observations.

    Raises:
        ParseError: If the format, a unit or the sequence of hours is not as expected.
    """
    try:
        answer: dict[str, Any] = json.loads(content)
        hourly, units, offset = (
            answer["hourly"],
            answer["hourly_units"],
            answer["utc_offset_seconds"],
        )
        moments = pd.to_datetime(pd.Series(hourly["time"]), format="%Y-%m-%dT%H:%M", utc=True)
    except (ValueError, KeyError, TypeError) as error:
        raise ParseError(f"unreadable answer from Open-Meteo: {error!r}") from error
    if offset != 0:
        raise ParseError(f"the times are not UTC but shifted by {offset} s")
    if moments.empty or not (moments.diff().dropna() == timedelta(hours=1)).all():
        raise ParseError("the hours are not complete and in order")

    start = pd.Timestamp(datetime.combine(period.start, time(), UTC))
    end = pd.Timestamp(datetime.combine(period.end, time(), UTC))
    parts = []
    for source, unit, variable, shift in _COLUMNS:
        values = hourly.get(source)
        if not isinstance(values, list) or len(values) != len(moments):
            raise ParseError(f"{source} is absent or has the wrong length")
        if units.get(source) != unit:
            raise ParseError(f"{source} has the unit {units.get(source)!r} instead of {unit!r}")
        try:
            value = pd.Series(values, dtype="float64")
        except (ValueError, TypeError) as error:
            raise ParseError(f"{source} contains something other than numbers") from error
        begin = (moments + shift).astype("datetime64[us, UTC]")
        frame = pd.DataFrame(
            {
                "location_id": location_id,
                "variable": variable,
                "interval_start": begin,
                "interval_end": begin + timedelta(hours=1),
                "value": value,
                "quality": Quality.UNCHECKED.value,
                "source_flag": None,
            }
        )
        frame.loc[value.isna(), "quality"] = Quality.MISSING.value
        parts.append(frame[(begin >= start) & (begin < end)])
    return to_observation_table(pd.concat(parts, ignore_index=True))
