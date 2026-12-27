"""Planted events and faults must get the right label, and no value may change."""

import numpy as np
import pandas as pd
import pytest

from terrascope.analytics.anomalies import Anomaly, Label, detect_anomalies, find_problems
from terrascope.analytics.panel import Member
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN, PRECIPITATION_SUM, Variable
from tests.unit.test_monthly import date
from tests.unit.test_panel import station

INDEX = pd.period_range("1991-01", "2020-12", freq="M")
REFERENCE = DatePeriod(date(1991, 1, 1), date(2021, 1, 1))
PERIOD = DatePeriod(date(2011, 1, 1), date(2021, 1, 1))
MEMBERS = [Member(**station(number).model_dump(), weight=1 / 8) for number in range(8)]
NAMES = [member.location_id for member in MEMBERS]
JULY = pd.Period("2015-07", freq="M")


def weather(variable: Variable) -> pd.DataFrame:
    """Stations that share most of their weather."""
    random = np.random.default_rng(1)
    shared = random.normal(size=(len(INDEX), 1))
    own = random.normal(size=(len(INDEX), 8))
    noise = np.clip(0.9 * shared + 0.4 * own, -2.2, 2.2)
    if variable is PRECIPITATION_SUM:
        return pd.DataFrame(60 + 18 * noise, index=INDEX, columns=NAMES)
    seasons = 10 + 8 * np.sin((INDEX.month.to_numpy() - 4) * np.pi / 6)
    return pd.DataFrame(seasons[:, np.newaxis] + 1.5 * noise, index=INDEX, columns=NAMES)


def detect(
    values: pd.DataFrame, variable: Variable = AIR_TEMPERATURE_MEAN, **more: object
) -> list[Anomaly]:
    before = values.copy()
    options = {"problems": {}, "pairs": {}} | more
    found = detect_anomalies(values, MEMBERS, variable, PERIOD, REFERENCE, **options)  # type: ignore[arg-type]
    pd.testing.assert_frame_equal(values, before)
    return found


def test_ordinary_weather_gives_almost_no_alarm() -> None:
    assert len(detect(weather(AIR_TEMPERATURE_MEAN))) <= 5


def test_a_month_that_is_extreme_everywhere_is_an_event() -> None:
    values = weather(AIR_TEMPERATURE_MEAN)
    values.loc[JULY] += 12
    found = [item for item in detect(values) if item.month == date(2015, 7, 1)]
    assert [item.location_id for item in found] == NAMES
    assert {item.label for item in found} == {Label.EVENT}
    assert all(item.score > 3.5 for item in found)
    assert found[0].evidence == ["the neighbours show the same departure"]
    assert found[0].value == values.loc[JULY, NAMES[0]]
    assert found[0].usual == pytest.approx(18, abs=1.5)


def test_an_extreme_at_one_station_without_other_evidence_stays_open() -> None:
    values = weather(AIR_TEMPERATURE_MEAN)
    values.loc[JULY] = 18.0
    values.loc[JULY, NAMES[2]] = 32.0
    [item] = [item for item in detect(values) if item.month == date(2015, 7, 1)]
    assert item.location_id == NAMES[2]
    assert item.label is Label.UNDETERMINED
    assert item.evidence == ["the neighbours do not show it"]


@pytest.mark.parametrize(
    ("variable", "value", "evidence"),
    [
        (PRECIPITATION_SUM, 600.0, "ten times too large"),
        (PRECIPITATION_SUM, 6.0, "ten times too small"),
        (AIR_TEMPERATURE_MEAN, 64.4, "in Fahrenheit"),
        (AIR_TEMPERATURE_MEAN, 291.0, "in Kelvin"),
    ],
)
def test_a_wrong_unit_is_a_suspected_error(variable: Variable, value: float, evidence: str) -> None:
    values = weather(variable)
    usual = 60.0 if variable is PRECIPITATION_SUM else 18.0
    values.loc[JULY] = usual
    values.loc[JULY, NAMES[2]] = value
    [item] = [item for item in detect(values, variable) if item.month == date(2015, 7, 1)]
    assert item.label is Label.DATA_ERROR
    assert item.evidence[0] == f"the value looks as if it were {evidence}"


def test_a_fault_that_the_neighbours_confirm_is_contradictory() -> None:
    values = weather(AIR_TEMPERATURE_MEAN)
    values.loc[JULY] += 12
    problems = {NAMES[0]: {JULY: ["the same daily value repeats"]}}
    found = [item for item in detect(values, problems=problems) if item.month == date(2015, 7, 1)]
    assert [item.label for item in found[:2]] == [Label.UNDETERMINED, Label.EVENT]


def test_era5_is_named_but_does_not_decide() -> None:
    values = weather(AIR_TEMPERATURE_MEAN)
    values.loc[JULY] = 18.0
    values.loc[JULY, NAMES[2]] = 32.0
    station_series = pd.Series(14.0, index=[JULY])
    for model, text in ((12.0, "ERA5 shows it too"), (1.0, "ERA5 does not show it")):
        pairs = {NAMES[2]: (station_series, pd.Series(model, index=[JULY]))}
        [item] = [i for i in detect(values, pairs=pairs) if i.month == date(2015, 7, 1)]
        assert item.label is Label.UNDETERMINED
        assert item.evidence[1].startswith(text)


def test_neighbours_with_the_opposite_departure_support_nothing() -> None:
    values = weather(AIR_TEMPERATURE_MEAN)
    values.loc[JULY] = 6.0
    values.loc[JULY, NAMES[2]] = 32.0
    found = [item for item in detect(values) if item.month == date(2015, 7, 1)]
    [item] = [item for item in found if item.location_id == NAMES[2]]
    assert item.neighbours_score is not None
    assert item.neighbours_score < -2
    assert item.label is Label.UNDETERMINED


def test_without_neighbours_or_reference_there_is_no_judgement() -> None:
    values = weather(AIR_TEMPERATURE_MEAN)
    values.loc[JULY] = np.nan
    values.loc[JULY, NAMES[0]] = 32.0
    [item] = [item for item in detect(values) if item.month == date(2015, 7, 1)]
    assert item.neighbours_score is None
    assert item.evidence == ["too few neighbours have a value"]
    values.loc[: pd.Period("2007-12", freq="M")] = np.nan  # 13 years are left
    assert detect(values) == []


def test_faults_are_found_in_the_daily_values() -> None:
    days = pd.date_range("2020-01-01", periods=120)
    temperature = pd.Series(np.arange(120) % 17, index=days, dtype="float64")
    temperature.iloc[2] = 60.0
    temperature.iloc[40:60] = 3.3
    problems = find_problems(temperature, AIR_TEMPERATURE_MEAN)
    assert problems == {
        pd.Period("2020-01", freq="M"): ["daily values that are physically implausible: 1"],
        pd.Period("2020-02", freq="M"): ["the same daily value repeats for 5 days or more"],
    }
    assert find_problems(pd.Series(0.0, index=days), PRECIPITATION_SUM) == {}
    assert len(find_problems(pd.Series(0.0, index=days), AIR_TEMPERATURE_MEAN)) == 4
    # Equal values on both sides of a gap are no repetition.
    gappy = pd.Series(1.5, index=days[::2])
    assert find_problems(gappy, AIR_TEMPERATURE_MEAN) == {}
