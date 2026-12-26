"""Calendar periods and daily measurement windows.

A daily value covers 24 hours, but not necessarily midnight to midnight. German rainfall
labelled 1 July is collected from 05:50 UTC on 1 July to 05:50 UTC on 2 July. Storing the
real window lets later steps compare like with like instead of joining on the date.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pandas as pd


@dataclass(frozen=True, slots=True)
class DatePeriod:
    """A half-open range of calendar days: ``start`` is included, ``end`` is not."""

    start: date
    end: date

    def __post_init__(self) -> None:
        if self.start >= self.end:
            raise ValueError(f"period start {self.start} must be before end {self.end}")

    def __contains__(self, day: date) -> bool:
        return self.start <= day < self.end

    @property
    def days(self) -> int:
        """Number of calendar days in the period."""
        return (self.end - self.start).days


@dataclass(frozen=True, slots=True)
class DailyWindow:
    """A 24-hour window that starts at a fixed offset from 00:00 UTC of the labelled day."""

    offset: timedelta

    def __post_init__(self) -> None:
        if abs(self.offset) >= timedelta(days=1):
            raise ValueError("window offset must be shorter than one day")

    def start_of(self, days: "pd.Series[pd.Timestamp]") -> "pd.Series[pd.Timestamp]":
        """Return the UTC start of the window for each labelled day (naive timestamps)."""
        return days.dt.tz_localize("UTC") + self.offset
