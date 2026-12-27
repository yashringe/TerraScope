"""A whole study with artificial stations, from daily values to the report."""

import re
from collections.abc import Iterator, Mapping
from datetime import date
from typing import Any
from uuid import UUID

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
from pydantic import ValidationError

from terrascope.analytics.panel import Criteria, PanelResult, select_panel
from terrascope.analytics.repeat import compare_results
from terrascope.analytics.sensitivity import Choice, Verdict
from terrascope.analytics.study import (
    AnomalyInputs,
    ChangeInputs,
    Study,
    StudyResult,
    find_unusual_months,
    list_needs,
    pair_monthly_anomalies,
    study_change,
)
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN
from terrascope.reports.study import render_study
from tests.unit.test_alignment import HOUR, series
from tests.unit.test_panel import STATES, station

DAY = 24 * HOUR
FIRST, LAST = date(1993, 1, 1), date(2010, 1, 1)
DAYS = pd.date_range(FIRST, LAST, inclusive="left")
HOSTILE = "<script>alert(1)</script>"
PANEL_ID = UUID(int=1)
INPUTS = ChangeInputs(
    panel_id=PANEL_ID,
    start=date(2003, 1, 1),
    end=date(2009, 1, 1),
    reference_start=date(1993, 1, 1),
    reference_end=date(2009, 1, 1),
    panels=20,
)


def make_daily(number: int, warming: float = 1.0) -> pa.Table:
    """One station that warms by some degrees per decade and has a wet day in every five."""
    random = np.random.default_rng(number)
    time = np.arange(len(DAYS)) / 365.25
    months = (DAYS.year - FIRST.year) * 12 + DAYS.month - 1
    shared = np.random.default_rng(99).normal(0, 0.3, 12 * 17)[months]
    seasons = 9 * np.sin((time - 0.3) * 2 * np.pi)
    temperature = 9 + seasons + warming * time / 10 + shared + random.normal(0, 0.5, len(DAYS))
    rain = np.where(random.random(len(DAYS)) < 0.2, random.gamma(2, 5, len(DAYS)), 0.0)
    name = {"location_id": f"{number:05}"}
    return pa.concat_tables(
        [
            series("air_temperature_mean", f"{FIRST}", DAY, temperature.tolist(), **name),
            series("precipitation_sum", f"{FIRST} 05:50", DAY, rain.tolist(), **name),
        ]
    )


def make_hourly(number: int, warming: float) -> pa.Table:
    """The other source: smooth temperatures, and rain that never changes."""
    hours = pd.date_range("2003-01-01", "2009-01-02", freq="h", inclusive="left")
    time = np.asarray((hours - pd.Timestamp(FIRST)) / pd.Timedelta(days=365.25))
    temperature = 8 + 9 * np.sin((time - 0.3) * 2 * np.pi) + warming * time / 10
    name = {"location_id": f"{number:05}"}
    return pa.concat_tables(
        [
            series("air_temperature", "2003-01-01", HOUR, temperature.tolist(), **name),
            series("precipitation_sum", "2003-01-01", HOUR, [0.1] * len(hours), **name),
        ]
    )


@pytest.fixture(scope="module")
def panel() -> PanelResult:
    stations = [station(number, STATES[number % 4]) for number in range(20)]
    stations[1] = stations[1].model_copy(update={"name": HOSTILE})
    return select_panel(stations, Criteria(size=16))


@pytest.fixture(scope="module")
def tables() -> dict[str, pa.Table]:
    return {f"station:{number:05}": make_daily(number) for number in range(20)}


@pytest.fixture(scope="module")
def with_model(panel: PanelResult, tables: dict[str, pa.Table]) -> dict[str, pa.Table]:
    members = [int(member.location_id) for member in panel.members]
    return tables | {f"model:{number:05}": make_hourly(number, 0.8) for number in members[:14]}


@pytest.fixture(scope="module")
def result(panel: PanelResult, with_model: dict[str, pa.Table]) -> StudyResult:
    return study_change(INPUTS, with_model, panel)


def test_the_planted_warming_is_found_and_robust(result: StudyResult) -> None:
    finding = result.findings[0]
    assert finding.change.per_decade == pytest.approx(1.0, abs=0.35)
    assert finding.change.change == pytest.approx((finding.change.per_decade or 0) * 0.6)
    assert finding.sensitivity is not None
    assert finding.sensitivity.verdict is Verdict.ROBUST
    assert finding.normal == pytest.approx(9.8, abs=0.3)
    assert [item.year for item in finding.years] == list(range(1993, 2009))
    assert finding.calendar[6].reference == pytest.approx(18.5, abs=1.0)
    assert len(finding.stations) == 16
    assert finding.months_examined == 16 * 72


def test_the_sources_are_compared_at_the_shared_stations_and_days(result: StudyResult) -> None:
    agreement = result.findings[0].agreement
    assert agreement is not None
    assert agreement.validation_type == "internal_consistency"
    assert agreement.stations == 14
    assert agreement.model_per_decade == pytest.approx(0.8, abs=0.05)
    assert agreement.station_per_decade == pytest.approx(1.0, abs=0.4)


def test_both_sources_are_averaged_over_the_same_days() -> None:
    """The model lacks the hot days, so they must not count for the station either."""
    period = DatePeriod(date(2003, 1, 1), date(2005, 1, 1))
    days = pd.date_range("2003-01-01", "2004-12-31")
    pairs = pd.DataFrame({"station": 5.0, "other": 4.0}, index=days)
    pairs.loc["2004-07-01":"2004-07-04", "station"] = 40.0
    pairs.loc["2004-07-01":"2004-07-04", "other"] = np.nan
    both = pair_monthly_anomalies(pairs, AIR_TEMPERATURE_MEAN, period)
    assert (both == 0).all(axis=None)


def test_a_model_that_cools_makes_the_finding_sensitive(
    panel: PanelResult, tables: dict[str, pa.Table]
) -> None:
    members = [int(member.location_id) for member in panel.members]
    cooling = {f"model:{number:05}": make_hourly(number, -1.0) for number in members}
    inputs = INPUTS.model_copy(update={"variables": ("air_temperature_mean",)})
    [finding] = study_change(inputs, tables | cooling, panel).findings
    assert finding.sensitivity is not None
    assert finding.sensitivity.changed_by == [Choice.SOURCE]


def test_a_repeated_study_gives_the_same_numbers(
    result: StudyResult, panel: PanelResult, with_model: dict[str, pa.Table]
) -> None:
    again = study_change(INPUTS, dict(reversed(with_model.items())), panel)
    comparison = compare_results(result.model_dump(mode="json"), again.model_dump(mode="json"))
    assert comparison.matches
    assert comparison.values_compared > 1000


def test_without_the_other_source_and_stations_the_test_is_incomplete(
    panel: PanelResult, tables: dict[str, pa.Table]
) -> None:
    members = {
        f"station:{m.location_id}": tables[f"station:{m.location_id}"] for m in panel.members
    }
    finding = study_change(INPUTS, members, panel).findings[0]
    assert finding.agreement is None
    assert finding.sensitivity is not None
    assert finding.sensitivity.verdict is Verdict.INCOMPLETE
    assert finding.sensitivity.not_tested == [Choice.PANELS, Choice.SOURCE]


def test_only_one_version_is_in_memory_at_a_time(
    panel: PanelResult, tables: dict[str, pa.Table]
) -> None:
    """Every table is asked for once. The worker reads it only then."""
    asked: list[str] = []

    class Lazy(Mapping[str, pa.Table]):
        def __getitem__(self, role: str) -> pa.Table:
            table = tables[role]
            asked.append(role)
            return table

        def __iter__(self) -> Iterator[str]:
            return iter(tables)

        def __len__(self) -> int:
            return len(tables)

        def __contains__(self, role: object) -> bool:
            return role in tables

    study_change(INPUTS, Lazy(), panel)
    assert sorted(asked) == sorted(tables)


def test_the_unusual_months_of_a_panel_can_be_asked_for_alone(
    result: StudyResult, panel: PanelResult, with_model: dict[str, pa.Table]
) -> None:
    fields = INPUTS.model_dump(exclude={"operation", "panels", "seed"})
    found = find_unusual_months(AnomalyInputs(**fields), with_model, panel)
    assert found.months_examined == sum(f.months_examined for f in result.findings)
    assert found.anomalies == [a for f in result.findings for a in f.anomalies]


def test_a_study_asks_for_candidates_but_needs_only_the_panel(panel: PanelResult) -> None:
    needs = list(list_needs(INPUTS, panel))
    required = [need.location_id for need in needs if need.required]
    assert required == [member.location_id for member in panel.members]
    assert len({need.role for need in needs}) == len(needs) == 20 + 16
    assert needs[0].period.start == date(1993, 1, 1)
    assert needs[-1].period.start == date(2003, 1, 1)
    fields = INPUTS.model_dump(exclude={"operation", "panels", "seed"})
    assert len(list(list_needs(AnomalyInputs(**fields), panel))) == 16 + 16


def test_missing_months_end_a_study_with_a_reason(
    panel: PanelResult, tables: dict[str, pa.Table]
) -> None:
    inputs = INPUTS.model_copy(update={"start": date(2005, 1, 1), "end": date(2015, 1, 1)})
    result = study_change(inputs, tables, panel)
    assert result.reason is not None
    assert result.reason.startswith("air_temperature_mean: only 60 of 120 months")
    assert result.findings[0].sensitivity is None
    page = render(result, panel, inputs)
    assert "There is no estimate" in page


@pytest.mark.parametrize(
    "changes",
    [
        {"start": "2015-02-01"},
        {"reference_end": "2020-07-01"},
        {"variables": ["air_temperature"]},
        {"variables": ["precipitation_sum", "precipitation_sum"]},
        {"variables": []},
        {"panels": 1},
    ],
)
def test_impossible_studies_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ChangeInputs.model_validate({"panel_id": str(PANEL_ID)} | changes)


def render(result: StudyResult, panel: PanelResult, inputs: ChangeInputs = INPUTS) -> str:
    return render_study(Study(UUID(int=2), inputs, panel, result, ["Source: Test, CC BY 4.0"]))


def test_the_report_shows_limits_checks_and_sources(
    result: StudyResult, panel: PanelResult
) -> None:
    result = result.model_copy(update={"warnings": ["3 of 16 stations moved within the period."]})
    page = render(result, panel)
    for text in (
        "Temperature rose by",
        "The direction is robust",
        "Observed precipitation change",
        "Internal consistency",
        "Reference comparison",
        "Synthetic ground truth",
        "Independent validation",
        "None. There is no comparison",
        "6 years are too few",
        "3 of 16 stations moved",
        "Source: Test, CC BY 4.0",
        "April\n2001",
        str(UUID(int=2)),
    ):
        assert text in page, text


def test_the_report_claims_neither_a_climate_trend_nor_a_cause(
    result: StudyResult, panel: PanelResult
) -> None:
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", render(result, panel))).lower()
    for claim in ("climate trend", "climate change", "caused by", "due to", "led to", "proves"):
        assert claim not in text


def test_a_hostile_station_name_stays_text_in_the_report(
    result: StudyResult, panel: PanelResult
) -> None:
    page = render(result, panel)
    assert "<script" not in page
    assert "&lt;script&gt;" in page


def test_figures_show_the_stored_values(result: StudyResult, panel: PanelResult) -> None:
    page = render(result, panel)
    finding = result.findings[0]
    year = finding.years[-1]
    assert f"<title>2008: +{year.anomaly:.2f} °C</title>" in page
    assert page.count("<polygon") == 2 * (16 + 2)
    assert "NaN" not in page
    assert "nan" not in re.findall(r'(?:x|y|cx|width|height|points)="([^"]*)"', page)


def test_different_results_are_named() -> None:
    first = {"a": 1.0, "b": [1, {"c": "x"}], "d": None, "e": []}
    assert compare_results(first, first).matches
    nearly = first | {"a": 1.0 + 1e-12}
    close = compare_results(first, nearly)
    assert close.matches
    assert 0 < close.largest_difference < 1e-9
    other = compare_results(first, {"a": 1.001, "b": [1, {"c": "y"}], "e": []})
    assert not other.matches
    assert other.examples == ["a", "b.1.c", "d"]
    assert other.values_different == 3
    assert not compare_results({"a": True}, {"a": 0}).matches
