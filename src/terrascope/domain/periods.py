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


def composites_of(period: DatePeriod, days: int, first: int = 1) -> list[DatePeriod]:
    """Return the satellite composites that lie completely in a period.

    Args:
        period: The days of interest.
        days: Length of a composite.
        first: Day of the year on which the first one starts. They start again every year, so the
            last one of each year is shorter.
    """
    found = []
    for year in range(period.start.year - 1, period.end.year + 1):
        start, restart = (date(y, 1, 1) + timedelta(days=first - 1) for y in (year, year + 1))
        while start < restart:
            end = min(start + timedelta(days=days), restart)
            if period.start <= start and end <= period.end:
                found.append(DatePeriod(start, end))
            start = end
    return found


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
