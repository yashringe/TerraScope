"""Does the answer survive other reasonable choices?

One estimate says little about its own fragility. The experiment repeats it while changing one
choice at a time, and reports how often the direction stays the same.
"""

from collections import Counter
from collections.abc import Callable, Sequence
from enum import StrEnum

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from terrascope.analytics.change import slope_per_decade
from terrascope.analytics.monthly import (
    anomalies_of,
    average_region,
    select_months,
)
from terrascope.analytics.panel import (
    Criteria,
    Member,
    PanelResult,
    Station,
    find_reasons,
    select_panel,
)
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import Variable

MOST = 0.90
"""Share of many similar variants, such as random panels, that must agree."""

RELAXED_COMPLETENESS = 0.80
RELAXED_GAP_DAYS = 365
"""Without longer gaps, a lower completeness would admit no further station."""

SHIFTS_YEARS = (-2, -1, 1, 2)


class Choice(StrEnum):
    """What a comparison changes."""

    STATIONS = "individual stations"
    STATES = "states left out"
    PANELS = "random panels"
    RELAXED = "less complete records"
    REFERENCE = "reference period"
    BOUNDARIES = "first and last year"
    SOURCE = "data source"


QUESTIONS = {
    Choice.STATIONS: "Is the change widespread, or driven by a few stations?",
    Choice.STATES: "Does one state dominate?",
    Choice.PANELS: "Does it matter which suitable stations are chosen?",
    Choice.RELAXED: "Does the demand for complete records change the answer?",
    Choice.REFERENCE: "Does it matter what counts as normal?",
    Choice.BOUNDARIES: "Does the result depend on the exact years?",
    Choice.SOURCE: "Does ERA5 show the same at the same places and days?",
}


class Verdict(StrEnum):
    """What the experiment says about the direction of a change."""

    ROBUST = "robust"
    SENSITIVE = "sensitive"
    INCOMPLETE = "incomplete"
    """No tested choice changes the direction, but not every comparison could be made."""


class Variant(BaseModel):
    """The estimate after one other choice."""

    label: str
    per_decade: float | None
    reason: str | None = Field(default=None, description="Why there is no estimate")


class Comparison(BaseModel):
    """All variants of one choice."""

    choice: Choice
    question: str
    needed: float = Field(description="Share of the variants that must keep the direction")
    variants: list[Variant]
    tested: int
    agreeing: int = Field(description="Variants with the direction of the main estimate")
    lowest: float | None
    median: float | None
    highest: float | None
    holds: bool | None = Field(description="Null if the comparison could not be made")
    reason: str | None = Field(description="Why it could not be made")


class Sensitivity(BaseModel):
    """The whole experiment for one finding."""

    verdict: Verdict
    changed_by: list[Choice] = Field(description="Choices that change the direction")
    not_tested: list[Choice]
    comparisons: list[Comparison]


def relax(panel: PanelResult) -> PanelResult:
    """Choose a panel by the same rule from stations with less complete records."""
    criteria = panel.criteria.model_copy(
        update={
            "min_completeness": min(panel.criteria.min_completeness, RELAXED_COMPLETENESS),
            "max_gap_days": max(panel.criteria.max_gap_days, RELAXED_GAP_DAYS),
        }
    )
    return select_panel([_judge_again(station, criteria) for station in panel.stations], criteria)


def _judge_again(station: Station, criteria: Criteria) -> Station:
    reasons = find_reasons(station.records, station.elevation_change_m, criteria)
    return station.model_copy(update={"rejected_because": reasons})


def candidates_of(panel: PanelResult) -> list[Station]:
    """Return every station that fulfils the criteria of the panel."""
    return [station for station in panel.stations if not station.rejected_because]


def weights_of(members: Sequence[Member]) -> "pd.Series[float]":
    """Return the share of each station in a regional average."""
    return pd.Series({member.location_id: member.weight for member in members}, dtype="float64")


def draw_panel(
    members: Sequence[Member], candidates: Sequence[Station], random: np.random.Generator
) -> "pd.Series[float]":
    """Draw other stations with the same number for each state and elevation band.

    Returns:
        The weight of each drawn station.
    """
    seats = Counter((member.state, member.band) for member in members)
    weight = {member.state: member.weight for member in members}
    drawn = {}
    for (state, band), count in sorted(seats.items()):
        pool = [s.location_id for s in candidates if (s.state, s.band) == (state, band)]
        for location_id in random.choice(pool, size=count, replace=False):
            drawn[str(location_id)] = weight[state]
    return pd.Series(drawn, dtype="float64")


def run_experiment(
    main: float,
    monthly: pd.DataFrame,
    panel: PanelResult,
    variable: Variable,
    period: DatePeriod,
    reference: DatePeriod,
    source: Comparison,
    panels: int,
    seed: int,
) -> Sensitivity:
    """Repeat the estimate with other stations, periods and reference years.

    Args:
        main: Slope per decade of the main estimate.
        monthly: Monthly values of all stations that are stored, one column each.
        panel: The fixed panel.
        variable: What was measured.
        period: The analysed period.
        reference: The reference period of the main estimate.
        source: The finished comparison with the other source.
        panels: Number of random panels.
        seed: Start of the random numbers.
    """
    anomalies = anomalies_of(monthly, reference)
    weights = weights_of(panel.members)

    def slope(weights: "pd.Series[float]", when: DatePeriod = period) -> float | None:
        return _slope_of(anomalies, weights, when, variable)

    stations = [
        Variant(
            label=f"{member.name} ({member.location_id})",
            per_decade=slope(weights[[member.location_id]]),
        )
        for member in panel.members
    ]
    without = []
    for state in sorted({member.state for member in panel.members}):
        rest = weights[[m.location_id for m in panel.members if m.state != state]]
        if len(rest):
            without.append(Variant(label=f"without {state}", per_decade=slope(rest)))
    references = [
        Variant(
            label=f"{when.start.year} to {when.end.year - 1}",
            per_decade=_slope_of(anomalies_of(monthly, when), weights, period, variable),
        )
        for when in dict.fromkeys((reference, period))
    ]
    comparisons = [
        compare(Choice.STATIONS, main, stations, MOST),
        compare(Choice.STATES, main, without),
        *_try_other_panels(main, slope, monthly, panel, panels, seed),
        compare(Choice.REFERENCE, main, references),
        compare(Choice.BOUNDARIES, main, _move_boundaries(period, weights, slope)),
        source,
    ]
    return judge(comparisons)


def _slope_of(
    anomalies: pd.DataFrame, weights: "pd.Series[float]", period: DatePeriod, variable: Variable
) -> float | None:
    """Return the slope per decade of the average of some stations."""
    chosen = select_months(anomalies[list(weights.index)], period)
    return slope_per_decade(average_region(chosen, weights), variable)


def _try_other_panels(
    main: float,
    slope: Callable[["pd.Series[float]"], float | None],
    monthly: pd.DataFrame,
    panel: PanelResult,
    panels: int,
    seed: int,
) -> list[Comparison]:
    candidates = candidates_of(panel)
    relaxed = relax(panel)
    results = []
    if reason := _find_absent([s.location_id for s in candidates], monthly):
        results.append(not_made(Choice.PANELS, reason))
    else:
        random = np.random.default_rng(seed)
        draws = [draw_panel(panel.members, candidates, random) for _ in range(panels)]
        variants = [
            Variant(label=f"panel {number}", per_decade=slope(draw))
            for number, draw in enumerate(draws, start=1)
        ]
        results.append(compare(Choice.PANELS, main, variants, MOST))
    if reason := _find_absent([m.location_id for m in relaxed.members], monthly):
        results.append(not_made(Choice.RELAXED, reason))
    else:
        label = f"{RELAXED_COMPLETENESS:.0%} complete, gaps up to {RELAXED_GAP_DAYS} days"
        variant = Variant(label=label, per_decade=slope(weights_of(relaxed.members)))
        results.append(compare(Choice.RELAXED, main, [variant]))
    return results


def _find_absent(location_ids: Sequence[str], monthly: pd.DataFrame) -> str | None:
    absent = [location_id for location_id in location_ids if location_id not in monthly]
    if not absent:
        return None
    return f"{len(absent)} of {len(location_ids)} stations have not been retrieved"


def _move_boundaries(
    period: DatePeriod, weights: "pd.Series[float]", slope: Callable[..., float | None]
) -> list[Variant]:
    variants = []
    for name, day in (("start", period.start), ("end", period.end)):
        for years in SHIFTS_YEARS:
            moved = {"start": period.start, "end": period.end}
            moved[name] = day.replace(year=day.year + years)
            label = f"{moved['start'].year} to {moved['end'].year - 1}"
            value = slope(weights, DatePeriod(**moved)) if moved["start"] < moved["end"] else None
            reason = None if value is not None else "too few months have been retrieved"
            variants.append(Variant(label=label, per_decade=value, reason=reason))
    return variants


def compare(
    choice: Choice, main: float, variants: Sequence[Variant], needed: float = 1.0
) -> Comparison:
    """Count how many variants keep the direction of the main estimate."""
    values = [v.per_decade for v in variants if v.per_decade is not None]
    if not values:
        return not_made(choice, "no variant has enough data")
    agreeing = sum(bool(np.sign(value) == np.sign(main)) for value in values)
    return Comparison(
        choice=choice,
        question=QUESTIONS[choice],
        needed=needed,
        variants=list(variants),
        tested=len(values),
        agreeing=agreeing,
        lowest=min(values),
        median=float(np.median(values)),
        highest=max(values),
        holds=agreeing >= needed * len(values),
        reason=None,
    )


def not_made(choice: Choice, reason: str) -> Comparison:
    """Record a comparison that lacks its data."""
    return Comparison(
        choice=choice,
        question=QUESTIONS[choice],
        needed=1.0,
        variants=[],
        tested=0,
        agreeing=0,
        lowest=None,
        median=None,
        highest=None,
        holds=None,
        reason=reason,
    )


def judge(comparisons: Sequence[Comparison]) -> Sensitivity:
    """Call a finding robust only if its direction holds in every comparison."""
    changed_by = [item.choice for item in comparisons if item.holds is False]
    not_tested = [item.choice for item in comparisons if item.holds is None]
    verdict = Verdict.ROBUST
    if changed_by:
        verdict = Verdict.SENSITIVE
    elif not_tested:
        verdict = Verdict.INCOMPLETE
    return Sensitivity(
        verdict=verdict,
        changed_by=changed_by,
        not_tested=not_tested,
        comparisons=list(comparisons),
    )
