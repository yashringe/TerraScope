"""Months: from daily values to monthly values, normals, anomalies and regional averages.

Months are the unit of every analysis over several years. A monthly series is a pandas Series
with a monthly ``PeriodIndex`` and null where too many days are missing.
"""

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc

from terrascope.domain.errors import SchemaError
from terrascope.domain.observations import Quality
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import Variable, VariableKind

type Values = "pd.Series[float]"

MIN_DAYS = {VariableKind.STATE: 0.80, VariableKind.ACCUMULATION: 0.95}
"""Share of the days that a month needs. A sum with a gap is always too small."""

MIN_DAYS_OF_COMPOSITES = 1 / 3
"""A composite often covers parts of two months, and then one without clouds still counts for the
month that has most of it. Plants change slowly, so ten days tell enough about a month."""

MIN_REFERENCE_YEARS = 0.80
"""Share of the reference years that a calendar month needs for its normal."""

MIN_WEIGHT = 0.80
"""Share of the panel, by weight, that a regional value needs."""

_DAY = pd.Timedelta(days=1)


def daily_values(observations: pa.Table, location_id: str, variable: Variable) -> Values:
    """Return the usable daily values of one location, indexed by day.

    Raises:
        SchemaError: If the values are not daily, or a day has more than one.
    """
    rows = observations.filter(
        (pc.field("location_id") == location_id) & (pc.field("variable") == variable.name)
    )
    frame = rows.select(["interval_start", "interval_end", "value", "quality"]).to_pandas()
    if variable.composite_days is not None:
        frame = _spread(frame)
    if not (frame["interval_end"] - frame["interval_start"] == _DAY).all():
        raise SchemaError("the analysis needs daily values")
    frame = frame[frame["value"].notna() & (frame["quality"] != Quality.REJECTED)]
    return by_day(frame["interval_start"], frame["value"])


def _spread(composites: pd.DataFrame) -> pd.DataFrame:
    """Give every day the value of its composite, so that a month weights each by its days."""
    days = (composites["interval_end"] - composites["interval_start"]) // _DAY
    spread = composites.loc[composites.index.repeat(days)]
    spread["interval_start"] += spread.groupby(level=0).cumcount() * _DAY
    spread["interval_end"] = spread["interval_start"] + _DAY
    return spread


def by_day(starts: "pd.Series[pd.Timestamp]", values: Values) -> Values:
    """Index values by the day that the provider means.

    A German day can start at 23:00 UTC on the day before, but its middle is on the right day.

    Raises:
        SchemaError: If a day has more than one value.
    """
    days = pd.DatetimeIndex(starts + _DAY / 2).tz_localize(None).normalize()
    if days.has_duplicates:
        day = days[days.duplicated()][0]
        raise SchemaError(f"{day:%Y-%m-%d} has more than one value")
    return pd.Series(values.to_numpy(), index=days, dtype="float64").sort_index()


def within(daily: Values, period: DatePeriod) -> Values:
    """Return the values of the days in the period."""
    index = pd.DatetimeIndex(daily.index)
    return daily[(index >= pd.Timestamp(period.start)) & (index < pd.Timestamp(period.end))]


def to_monthly(daily: Values, variable: Variable, period: DatePeriod) -> Values:
    """Average or sum the days of each month of a period. Nothing is filled in.

    The result has every month, and null where too few days have a value. A month whose sum lacks
    one day is kept as it is and therefore slightly too small.
    """
    daily = within(daily, period)
    grouped = daily.groupby(pd.DatetimeIndex(daily.index).to_period("M"))
    result = grouped.mean() if variable.kind is VariableKind.STATE else grouped.sum()
    months = months_of(period)
    counts = grouped.count().reindex(months, fill_value=0)
    needed = MIN_DAYS[variable.kind] if variable.composite_days is None else MIN_DAYS_OF_COMPOSITES
    enough = counts >= months.days_in_month * needed
    return result.reindex(months).where(enough)


def months_of(period: DatePeriod) -> pd.PeriodIndex:
    """Return the months of a period that starts and ends on the first day of a month."""
    if period.start.day != 1 or period.end.day != 1:
        raise ValueError("the period must start and end on the first day of a month")
    return pd.period_range(period.start, period.end, freq="M")[:-1]


def select_months[T: (pd.Series, pd.DataFrame)](data: T, period: DatePeriod) -> T:
    """Return the rows of a period. Months that the data does not have are null."""
    return data.reindex(months_of(period))


def normals_of[T: (pd.Series, pd.DataFrame)](monthly: T, reference: DatePeriod) -> T:
    """Return the mean of each calendar month (1 to 12) over the reference period.

    A calendar month is null if fewer than 80% of its reference years have a value.
    """
    selected = select_months(monthly, reference)
    grouped = selected.groupby(_calendar_months(selected))
    years = len(selected) / 12
    return grouped.mean().where(grouped.count() >= years * MIN_REFERENCE_YEARS)


def anomalies_of[T: (pd.Series, pd.DataFrame)](monthly: T, reference: DatePeriod) -> T:
    """Subtract from each value the normal of its calendar month.

    This removes the seasons, and with them the constant difference between a mountain and a valley.
    """
    normals = normals_of(monthly, reference).reindex(_calendar_months(monthly))
    normals.index = monthly.index
    return monthly - normals


def in_season(monthly: Values, variable: Variable) -> Values:
    """Return only the months in which the variable is compared between years."""
    return monthly[_calendar_months(monthly).isin(variable.season)]


def average_region(anomalies: pd.DataFrame, weights: "pd.Series[float]") -> Values:
    """Average the stations (columns) with their weights.

    If a station has no value for a month, the others take over its weight, as long as they stand
    for at least 80% of the panel. Otherwise the month is null.
    """
    weights = weights.reindex(anomalies.columns)
    present = anomalies.notna().mul(weights, axis="columns").sum(axis="columns")
    total = anomalies.mul(weights, axis="columns").sum(axis="columns")
    return (total / present).where(present >= weights.sum() * MIN_WEIGHT - 1e-9)


def to_yearly(monthly: Values, months: int = 12) -> Values:
    """Average the months of each year. A year without all of them is null."""
    grouped = monthly.groupby(pd.PeriodIndex(monthly.index).year)
    return grouped.mean().where(grouped.count() == months)


def _calendar_months(data: "pd.Series[float] | pd.DataFrame") -> pd.Index:
    return pd.PeriodIndex(data.index).month
