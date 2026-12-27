"""A result that hangs on one choice must be called sensitive, and a solid one robust."""

from collections import Counter
from datetime import date

import numpy as np
import pandas as pd
import pytest

from terrascope.analytics.change import slope_per_decade
from terrascope.analytics.monthly import anomalies_of, average_region, select_months
from terrascope.analytics.panel import Band, Criteria, PanelResult, Record, select_panel
from terrascope.analytics.sensitivity import (
    Choice,
    Sensitivity,
    Variant,
    Verdict,
    candidates_of,
    compare,
    draw_panel,
    judge,
    not_made,
    relax,
    run_experiment,
    weights_of,
)
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN
from tests.unit.test_panel import STATES, station

PERIOD = DatePeriod(date(2015, 1, 1), date(2026, 1, 1))
REFERENCE = DatePeriod(date(1991, 1, 1), date(2021, 1, 1))
INDEX = pd.period_range("1991-01", "2027-12", freq="M")
STORED = pd.Period("2026-01", freq="M") > INDEX


def make_panel() -> PanelResult:
    """160 stations in 16 states. Ten of them have records that only relaxed criteria accept."""
    stations = [station(number, STATES[number % 16]) for number in range(160)]
    for number in range(0, 160, 16):
        records = {
            name: Record(completeness=0.9, longest_gap_days=100) for name in stations[0].records
        }
        reason = {"rejected_because": ["gap of 100 days"], "records": records}
        stations[number] = stations[number].model_copy(update=reason)
    return select_panel(stations, Criteria(size=48))


# All stations of the first state are rejected, so the panel covers only 15 states.
PANEL = make_panel()
SOURCE = compare(Choice.SOURCE, 1.0, [Variant(label="ERA5", per_decade=0.9)])
YEARS = np.arange(len(INDEX)) / 12


def weather(per_decade: float, spread: float = 0.3) -> pd.DataFrame:
    """Every station gets the same change, with its own small noise."""
    names = [s.location_id for s in PANEL.stations]
    noise = np.random.default_rng(1).normal(0, spread, (len(INDEX), len(names)))
    values = pd.DataFrame(noise + per_decade * YEARS[:, np.newaxis] / 10, INDEX, names)
    return values[STORED].reindex(INDEX)


def experiment(monthly: pd.DataFrame, panels: int = 30) -> Sensitivity:
    """Run the experiment on an estimate that rises, as all planted ones do."""
    weights = weights_of(PANEL.members)
    regional = average_region(anomalies_of(monthly[list(weights.index)], REFERENCE), weights)
    main = slope_per_decade(select_months(regional, PERIOD), AIR_TEMPERATURE_MEAN)
    assert main is not None
    assert main > 0
    return run_experiment(
        main, monthly, PANEL, AIR_TEMPERATURE_MEAN, PERIOD, REFERENCE, SOURCE, panels, seed=1
    )


def test_a_change_that_every_station_shows_is_robust() -> None:
    result = experiment(weather(1.0))
    assert result.verdict is Verdict.ROBUST
    assert result.changed_by == []
    by_choice = {item.choice: item for item in result.comparisons}
    assert list(by_choice) == list(Choice)
    assert by_choice[Choice.STATIONS].tested == 48
    assert by_choice[Choice.STATES].tested == 15
    assert by_choice[Choice.PANELS].tested == 30
    # Written down before the first run: another baseline should barely change the slope.
    first, second = by_choice[Choice.REFERENCE].variants
    assert first.per_decade == pytest.approx(second.per_decade, abs=0.02)
    boundaries = by_choice[Choice.BOUNDARIES]
    assert [v.label for v in boundaries.variants if v.reason] == ["2015 to 2026", "2015 to 2027"]
    assert boundaries.tested == 6


def test_a_planted_fragile_result_is_called_sensitive() -> None:
    """All stations fall until 2020 and rise afterwards, so the years decide the direction."""
    monthly = weather(0.0, spread=0.02)
    turning = np.abs(YEARS - (2020 - 1991)) * 0.5
    result = experiment(monthly.add(turning, axis="index"))
    assert result.verdict is Verdict.SENSITIVE
    assert result.changed_by == [Choice.BOUNDARIES]


def test_a_change_of_one_large_state_is_called_sensitive() -> None:
    monthly = weather(-0.1, spread=0.05)
    bavaria = [m.location_id for m in PANEL.members if m.state == "Bayern"]
    monthly[bavaria] = monthly[bavaria].add(2.0 * YEARS / 10, axis="index")
    result = experiment(monthly)
    assert result.verdict is Verdict.SENSITIVE
    assert {Choice.STATIONS, Choice.STATES} <= set(result.changed_by)


def test_absent_stations_make_the_experiment_incomplete_and_not_robust() -> None:
    members = [member.location_id for member in PANEL.members]
    result = experiment(weather(1.0)[members])
    assert result.verdict is Verdict.INCOMPLETE
    assert result.not_tested == [Choice.PANELS, Choice.RELAXED]
    reason = result.comparisons[2].reason
    assert reason is not None
    assert "stations have not been retrieved" in reason


def test_a_failed_comparison_counts_more_than_an_absent_one() -> None:
    against = compare(Choice.STATES, 1.0, [Variant(label="x", per_decade=-1.0)])
    result = judge([against, not_made(Choice.SOURCE, "no data")])
    assert result.verdict is Verdict.SENSITIVE
    assert (result.changed_by, result.not_tested) == ([Choice.STATES], [Choice.SOURCE])


@pytest.mark.parametrize(("agreeing", "holds"), [(9, True), (8, False)])
def test_nine_of_ten_similar_variants_are_enough(agreeing: int, holds: bool) -> None:
    variants = [Variant(label=str(n), per_decade=1.0 if n < agreeing else -1.0) for n in range(10)]
    assert compare(Choice.PANELS, 0.2, variants, 0.9).holds is holds
    assert compare(Choice.STATES, 0.2, variants).holds is False


def test_random_panels_keep_the_number_for_each_state_and_band() -> None:
    random = np.random.default_rng(1)
    candidates = candidates_of(PANEL)
    first, second = (draw_panel(PANEL.members, candidates, random) for _ in range(2))
    assert set(first.index) != set(second.index)
    assert first.sum() == pytest.approx(1.0)
    states = {s.location_id: (s.state, s.band) for s in PANEL.stations}
    expected = Counter((m.state, m.band) for m in PANEL.members)
    assert Counter(states[name] for name in first.index) == expected
    assert set(first.index) <= {s.location_id for s in candidates}


def test_a_random_panel_does_not_replace_a_mountain_with_a_valley() -> None:
    stations = [
        station(number, "Bayern", band=Band.HIGH if number % 5 == 0 else Band.LOW)
        for number in range(100)
    ]
    panel = select_panel(stations, Criteria(size=16))
    high = {s.location_id for s in stations if s.band is Band.HIGH}
    chosen = sum(member.location_id in high for member in panel.members)
    random = np.random.default_rng(1)
    for _ in range(20):
        draw = draw_panel(panel.members, stations, random)
        assert sum(name in high for name in draw.index) == chosen


def test_a_relaxed_panel_accepts_longer_gaps() -> None:
    assert len(candidates_of(PANEL)) == 150
    assert len(candidates_of(relax(PANEL))) == 160
    assert relax(PANEL).states_without_station == []
    assert all(s.band is Band.LOW for s in relax(PANEL).members)
