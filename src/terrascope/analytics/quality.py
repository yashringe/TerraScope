"""Findings about the quality of a set of observations. Nothing is changed or removed."""

from collections.abc import Hashable
from datetime import UTC, datetime, time, timedelta
from typing import cast

import numpy as np
import pandas as pd
import pyarrow as pa
from pydantic import BaseModel, Field

from terrascope.domain.periods import DatePeriod, composites_of
from terrascope.domain.variables import VARIABLES, Variable

RULE_SET = "1"
"""Must change whenever a rule or limit changes, so that old and new reports stay apart."""

REPEATED_DAYS = 5
REPEATED_HOURS = 24
"""An instrument that is stuck repeats one value. Real weather seldom does it this long."""

MAX_EXAMPLES = 5


class Example(BaseModel):
    """One conspicuous value."""

    interval_start: datetime
    value: float


class Gap(BaseModel):
    """A stretch without any usable value."""

    start: datetime
    intervals: int


class VariableQuality(BaseModel):
    """Findings for one variable at one location.

    ``expected`` = distinct intervals with a value + ``missing`` + ``absent``.
    """

    location_id: str
    variable: str
    interval_hours: float
    rows: int
    expected: int = Field(description="Intervals in the requested period")
    with_value: int
    missing: int = Field(description="Reported by the provider without a value")
    absent: int = Field(description="No row at all")
    duplicates: int = Field(description="Extra rows for an interval that already has one")
    outside_period: int
    out_of_range: int = Field(description="Physically implausible")
    out_of_range_examples: list[Example]
    repeated: int = Field(description="Values in long runs of one identical value")
    longest_repetition: int
    gaps: int
    longest_gap: Gap | None
    by_quality: dict[str, int]
    source_flags: dict[str, int] = Field(description="The provider's own codes, unchanged")

    @property
    def completeness(self) -> float:
        """Share of the expected intervals that have a value."""
        return self.with_value / self.expected


class QualityReport(BaseModel):
    """All findings for one dataset version."""

    rule_set: str = RULE_SET
    start: datetime
    end: datetime
    variables: list[VariableQuality]


def check_quality(observations: pa.Table, period: DatePeriod) -> QualityReport:
    """Examine every location and variable separately."""
    frame = observations.to_pandas()
    start = datetime.combine(period.start, time(), UTC)
    end = datetime.combine(period.end, time(), UTC)
    groups = frame.groupby(["location_id", "variable"], sort=True)
    return QualityReport(
        start=start,
        end=end,
        variables=[_check(key, group, start, end) for key, group in groups],
    )


def _check(key: Hashable, rows: pd.DataFrame, start: datetime, end: datetime) -> VariableQuality:
    location_id, name = cast("tuple[str, str]", key)
    variable = VARIABLES[name]
    step = (rows["interval_end"] - rows["interval_start"]).mode()[0]
    composites = _composites(variable, rows, start, end)
    expected = len(composites) or int((end - start) / step)
    # The middle decides which interval a row belongs to, because windows start at odd times.
    middle = rows["interval_start"] + (rows["interval_end"] - rows["interval_start"]) / 2
    slot = np.floor((middle - pd.Timestamp(start)) / step).astype("int64")
    if len(composites):  # The last composite of a year is shorter, so counting steps would drift.
        slot = pd.Series(composites.searchsorted(middle, side="right") - 1, index=rows.index)
    inside = (slot >= 0) & (slot < expected)
    rows, slot = rows[inside], slot[inside]

    values = np.full(expected, np.nan)
    first = ~slot.duplicated()
    # The first row with a value counts, so a repeated row cannot hide one.
    usable = rows["value"].notna()
    chosen = ~slot[usable].duplicated()
    values[slot[usable][chosen]] = rows.loc[usable, "value"][chosen]
    with_value = int((~np.isnan(values)).sum())
    distinct = int(first.sum())

    implausible = rows[(rows["value"] < variable.lowest) | (rows["value"] > variable.highest)]
    repeated, longest = _repetitions(values, variable, step)
    gaps = _runs(np.isnan(values))
    longest_gap = max(gaps, key=lambda gap: gap[1], default=None)
    return VariableQuality(
        location_id=location_id,
        variable=name,
        interval_hours=step / timedelta(hours=1),
        rows=len(inside),
        expected=expected,
        with_value=with_value,
        missing=distinct - with_value,
        absent=expected - distinct,
        duplicates=len(rows) - distinct,
        outside_period=int((~inside).sum()),
        out_of_range=len(implausible),
        out_of_range_examples=[
            Example(interval_start=begin.to_pydatetime(), value=value)
            for begin, value in implausible[["interval_start", "value"]]
            .head(MAX_EXAMPLES)
            .itertuples(index=False)
        ],
        repeated=repeated,
        longest_repetition=longest,
        gaps=len(gaps),
        longest_gap=Gap(
            start=composites[longest_gap[0]] if len(composites) else start + longest_gap[0] * step,
            intervals=longest_gap[1],
        )
        if longest_gap
        else None,
        by_quality=_count(rows["quality"]),
        source_flags=_count(rows["source_flag"].dropna()),
    )


def _composites(
    variable: Variable, rows: pd.DataFrame, start: datetime, end: datetime
) -> pd.DatetimeIndex:
    """Return when each composite of a period starts. Empty for other variables."""
    if variable.composite_days is None:
        return pd.DatetimeIndex([], tz="UTC")
    period = DatePeriod(start.date(), end.date())
    # Each satellite starts on its own day of the year, and every row shows which one.
    offset = (rows["interval_start"].min().day_of_year - 1) % variable.composite_days
    composites = composites_of(period, variable.composite_days, offset + 1)
    return pd.DatetimeIndex([pd.Timestamp(item.start, tz="UTC") for item in composites])


def _repetitions(values: np.ndarray, variable: Variable, step: pd.Timedelta) -> tuple[int, int]:
    """Return how many values are in long repetitions, and the length of the longest one."""
    limit = REPEATED_DAYS if step >= timedelta(days=1) else REPEATED_HOURS
    # A dry week repeats zero, and that is no fault. A comparison with a gap is always false.
    ignored = values == 0 if variable.lowest == 0 else np.zeros(len(values), dtype=bool)
    same = np.zeros(len(values), dtype=bool)
    same[1:] = (values[1:] == values[:-1]) & ~ignored[1:]
    lengths = [length + 1 for _, length in _runs(same)]
    long = [length for length in lengths if length >= limit]
    return sum(long), max(lengths, default=0)


def _runs(marked: np.ndarray) -> list[tuple[int, int]]:
    """Return the position and length of each run of marked entries."""
    edges = np.flatnonzero(np.diff(np.concatenate([[False], marked, [False]]).astype("int8")))
    return [(int(a), int(b - a)) for a, b in zip(edges[::2], edges[1::2], strict=True)]


def _count(column: "pd.Series[str]") -> dict[str, int]:
    counts = column.value_counts().sort_index()
    return {str(name): int(count) for name, count in counts.items()}
