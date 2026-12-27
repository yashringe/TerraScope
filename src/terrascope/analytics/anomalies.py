"""Unusual months, and the evidence for what they are.

A detector finds unusual values, and a second step weighs the evidence. One score alone cannot
tell a broken instrument from a heat wave. Nothing is deleted or changed.
"""

from collections.abc import Mapping, Sequence
from datetime import date
from enum import StrEnum

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from terrascope.analytics.monthly import Values, select_months
from terrascope.analytics.panel import Member
from terrascope.analytics.quality import REPEATED_DAYS
from terrascope.domain.geography import distance_km
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import Variable, VariableKind

THRESHOLD = 3.5
"""Robust z-score from which a month is unusual."""

NEIGHBOURS = 5
MIN_NEIGHBOURS = 3
SHARED = 2.0
"""Median z-score of the neighbours from which they show the same departure."""

MIN_YEARS = 15
"""Values of a calendar month that are needed to know what is usual."""

UNIT_TOLERANCE = 0.1
UNIT_TOLERANCE_K = 1.5

_MAD_TO_SIGMA = 1.4826


class Label(StrEnum):
    """What the evidence points to."""

    DATA_ERROR = "suspected_data_error"
    EVENT = "plausible_event"
    UNDETERMINED = "undetermined"


class Anomaly(BaseModel):
    """One unusual month of one station."""

    location_id: str
    name: str
    month: date = Field(description="First day of the month")
    value: float
    usual: float = Field(description="Median of this calendar month in the reference period")
    unit: str
    score: float = Field(description="Robust z-score. Far from zero means unusual")
    neighbours_score: float | None = Field(description="Median score of the nearest stations")
    label: Label
    evidence: list[str]


def find_problems(daily: Values, variable: Variable) -> dict[pd.Period, list[str]]:
    """Find the months with daily values that point to an instrument fault."""
    months = pd.DatetimeIndex(daily.index).to_period("M")
    problems: dict[pd.Period, list[str]] = {}
    outside = (daily < variable.lowest) | (daily > variable.highest)
    for month, count in outside.groupby(months).sum().items():
        if count:
            problems.setdefault(_month(month), []).append(
                f"daily values that are physically implausible: {count}"
            )
    # A new run starts where the value changes or a day is missing.
    gap = pd.Series(daily.index, index=daily.index).diff() != pd.Timedelta(days=1)
    run = ((daily != daily.shift()) | gap).cumsum()
    lengths = daily.groupby(run).transform("count")
    # A dry week repeats zero, and that is no fault.
    stuck = (lengths >= REPEATED_DAYS) & ~((daily == 0) & (variable.lowest == 0))
    for month in months[stuck.to_numpy()].unique():
        problems.setdefault(month, []).append(
            f"the same daily value repeats for {REPEATED_DAYS} days or more"
        )
    return problems


def score_months(monthly: pd.DataFrame, variable: Variable, reference: DatePeriod) -> pd.DataFrame:
    """Return how unusual each value is among the same calendar months of its station.

    Median and median deviation describe the usual months without being moved by the unusual ones.
    Rain has a long tail of wet months, and its cube root is nearly symmetric.
    """
    values = monthly.transform(np.cbrt) if variable.kind is VariableKind.ACCUMULATION else monthly
    usual = select_months(values, reference)
    middle = _by_calendar_month(usual, values.index)
    spread = _by_calendar_month(
        (usual - _by_calendar_month(usual, usual.index)).abs(), values.index
    )
    # A spread of zero would make every other value infinitely unusual.
    return (values - middle) / (spread.where(spread > 0) * _MAD_TO_SIGMA)


def _by_calendar_month(data: pd.DataFrame, index: pd.Index) -> pd.DataFrame:
    """Return the median of the matching calendar month for each month of the index."""
    grouped = data.groupby(pd.PeriodIndex(data.index).month)
    median = grouped.median().where(grouped.count() >= MIN_YEARS)
    result = median.reindex(pd.PeriodIndex(index).month)
    result.index = index
    return result


def detect_anomalies(
    monthly: pd.DataFrame,
    members: Sequence[Member],
    variable: Variable,
    period: DatePeriod,
    reference: DatePeriod,
    problems: Mapping[str, Mapping[pd.Period, list[str]]],
    pairs: Mapping[str, tuple[Values, Values]],
) -> list[Anomaly]:
    """Find the unusual months of all stations and label them.

    Args:
        monthly: Monthly values, with one column for each station.
        members: The stations of the panel.
        variable: What was measured.
        period: Where to look for unusual months.
        reference: What is usual.
        problems: Signs of instrument faults, by station and month.
        pairs: Anomalies of the station and of ERA5, by station, both against the same reference.
    """
    scores = score_months(monthly, variable, reference)
    selected = select_months(scores, period)
    usual = _by_calendar_month(select_months(monthly, reference), monthly.index)
    found = []
    for member in members:
        column = selected[member.location_id]
        nearest = sorted(
            (other for other in members if other is not member),
            key=lambda other: distance_km(member.point, other.point),
        )[:NEIGHBOURS]
        around = selected[[other.location_id for other in nearest]]
        for month in column.index[column.abs() >= THRESHOLD]:
            score = float(column[month])
            shown = around.loc[month].dropna()
            neighbours = float(shown.median()) if len(shown) >= MIN_NEIGHBOURS else None
            value = float(monthly.loc[month, member.location_id])
            normal = float(usual.loc[month, member.location_id])
            faults = list(problems.get(member.location_id, {}).get(month, []))
            others = [other.location_id for other in nearest]
            faults += _find_unit_factor(
                value, normal, monthly.loc[month, others], usual.loc[month, others], variable
            )
            label, evidence = _weigh(
                score, neighbours, faults, _shown_by_era5(pairs.get(member.location_id), month)
            )
            found.append(
                Anomaly(
                    location_id=member.location_id,
                    name=member.name,
                    month=month.start_time.date(),
                    value=value,
                    usual=normal,
                    unit=variable.unit,
                    score=score,
                    neighbours_score=neighbours,
                    label=label,
                    evidence=evidence,
                )
            )
    return sorted(found, key=lambda item: (item.month, item.location_id))


def _weigh(
    score: float, neighbours: float | None, faults: list[str], in_era5: bool | None
) -> tuple[Label, list[str]]:
    """Weigh the evidence. If it is missing or contradictory, the label stays open."""
    evidence = list(faults)
    shared = neighbours is not None and neighbours * np.sign(score) >= SHARED
    if neighbours is None:
        evidence.append("too few neighbours have a value")
    elif shared:
        evidence.append("the neighbours show the same departure")
    else:
        evidence.append("the neighbours do not show it")
    if in_era5 is not None:
        evidence.append(
            "ERA5 shows it too, which is weak support because the sources share inputs"
            if in_era5
            else "ERA5 does not show it"
        )
    if shared:
        return (Label.UNDETERMINED if faults else Label.EVENT), evidence
    return (Label.DATA_ERROR if faults else Label.UNDETERMINED), evidence


def _shown_by_era5(pair: tuple[Values, Values] | None, month: pd.Period) -> bool | None:
    """Return whether ERA5 has at least half of the departure, or None if it has no value."""
    if pair is None:
        return None
    station, model = (float(series.get(month, np.nan)) for series in pair)
    if np.isnan(station) or np.isnan(model):
        return None
    return bool(model * np.sign(station) >= abs(station) / 2)


def _find_unit_factor(
    value: float, normal: float, around: Values, usual: Values, variable: Variable
) -> list[str]:
    """Check whether the value would fit the neighbours in another unit."""
    if variable.kind is VariableKind.ACCUMULATION:
        expected = normal * float((around / usual).median())
        wrong = {"ten times too large": expected * 10, "ten times too small": expected / 10}
        close = {
            name: other > 0 and abs(value - other) <= UNIT_TOLERANCE * other
            for name, other in wrong.items()
        }
    else:
        expected = normal + float((around - usual).median())
        wrong = {"in Fahrenheit": expected * 1.8 + 32, "in Kelvin": expected + 273.15}
        close = {name: abs(value - other) <= UNIT_TOLERANCE_K for name, other in wrong.items()}
    return [f"the value looks as if it were {name}" for name, fits in close.items() if fits]


def _month(value: object) -> pd.Period:
    return pd.Period(str(value), freq="M")
