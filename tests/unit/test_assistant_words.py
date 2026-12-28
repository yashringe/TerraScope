"""What the assistant finds in the words of a user, without any language model."""

from datetime import date

import pytest

from terrascope.assistant.periods import describe_period, find_periods, select_period
from terrascope.assistant.proposal import Quantity
from terrascope.assistant.words import (
    PlaceKind,
    StationInfo,
    contains,
    find_known_places,
    find_place,
    fold,
    is_no,
    is_yes,
    names_variable,
)
from terrascope.domain.geography import Point

TODAY = date(2026, 6, 15)
HERE = Point(50.0, 9.0)
STATIONS = [
    StationInfo("03164", "Cölbe, Kr. Marburg-Biedenkopf", "Hessen", HERE),
    StationInfo("01975", "Hamburg-Fuhlsbüttel", "Hamburg", HERE),
    StationInfo("01981", "Hamburg-Neuwiedenthal", "Hamburg", HERE),
    StationInfo("03379", "München-Stadt", "Bayern", HERE),
    StationInfo("01420", "Frankfurt/Main", "Hessen", HERE),
    StationInfo("02564", "Kiel-Holtenau", "Schleswig-Holstein", HERE),
]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("between 2015 and 2025", "2015 to 2025"),
        ("2015-2025", "2015 to 2025"),
        ("2015 \N{EN DASH} 2025", "2015 to 2025"),
        ("from 2015 to the end of 2025", "2015 to 2025"),
        ("since 2010", "2010 to 2025"),
        ("from March 2010 until today", "March 2010 to December 2025"),
        ("the last ten years", "2016 to 2025"),
        ("the past 30 years", "1996 to 2025"),
        ("the last decade", "2016 to 2025"),
        ("last year", "2025"),
        ("in the 1990s", "1990 to 1999"),
        ("in March 2018", "March 2018"),
        ("March to June 2018", "March 2018 to June 2018"),
        ("Dec 2015 to Jan 2017", "December 2015 to January 2017"),
        ("2015-03-01 to 2016-02-28", "2015-03-01 to 2016-02-28"),
        ("in 2018", "2018"),
        ("in 2030", "2030"),
    ],
)
def test_periods_are_read_by_rules(text: str, expected: str) -> None:
    [found] = find_periods(f"Rain {text}?", TODAY)
    assert found.period is not None
    assert describe_period(found.period) == expected


def test_an_open_end_is_an_assumption_that_the_answer_names() -> None:
    [found] = find_periods("warmer since 2010?", TODAY)
    assert found.note == "I read “since 2010” as until the end of 2025."
    [found] = find_periods("the last 5 years", TODAY)
    assert found.note == "I read “last 5 years” as 2021 to 2025, in complete years."


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("from 2025 to 2015", "the end is before the start"),
        ("in summer 2018", "I cannot select single seasons"),
        ("until 2020", "the first year is missing"),
        ("since 2026", "no complete year"),
        ("2015-13-01 to 2016-01-01", "does not exist"),
        ("the last 900 years", "not a usable number"),
    ],
)
def test_unusable_periods_say_what_is_wrong(text: str, problem: str) -> None:
    [found] = find_periods(text, TODAY)
    assert found.period is None
    assert problem in (found.problem or "")


def test_two_years_without_between_are_no_period() -> None:
    texts = [found.text for found in find_periods("in 2010 and 2020", TODAY)]
    assert texts == ["2010", "2020"]


def test_a_reference_period_is_told_apart_from_the_analysed_one() -> None:
    found = find_periods("2015 to 2025 compared to the normal of 1961 to 1990", TODAY)
    assert [period.is_reference for period in found] == [False, True]
    [short] = find_periods("compared to 2015", TODAY)
    assert not short.is_reference


def test_other_numbers_are_no_years() -> None:
    assert find_periods("above 2000 m with 1000 mm at 2000 stations", TODAY) == []


def test_a_partly_marked_period_is_completed() -> None:
    periods = find_periods("from 1991 to 2000 and from 2015 to 2025", TODAY)
    for words in ("2015", "from 2015 to 2025", "2015 to", "2015 until 2025"):
        found = select_period(words, periods)
        assert found is not None
        assert found.text == "2015 to 2025"
    assert select_period("1950", periods) is None


def test_words_are_compared_without_case_accents_and_punctuation() -> None:
    assert fold("  Müller-Straße, Kr. X!") == "mueller strasse kr x"
    assert contains("How is GERMANY?", "germany")
    assert not contains("How is Germany?", "many")
    assert not contains("anything", " ?!")


def test_a_variable_needs_a_word_that_can_mean_it() -> None:
    assert names_variable("get wetter", Quantity.PRECIPITATION)
    assert names_variable("Niederschlag", Quantity.PRECIPITATION)
    assert not names_variable("get wetter", Quantity.TEMPERATURE)
    assert not names_variable("train", Quantity.PRECIPITATION)
    assert not names_variable("wind", Quantity.OTHER)


@pytest.mark.parametrize(
    ("words", "kind", "stations"),
    [
        ("Germany", PlaceKind.COUNTRY, []),
        ("in Deutschland", PlaceKind.COUNTRY, []),
        ("Bavaria", PlaceKind.STATE, ["03379"]),
        ("Hesse", PlaceKind.STATE, ["03164", "01420"]),
        ("Hamburg", PlaceKind.STATION, ["01975", "01981"]),
        ("hamburg fuhlsbuettel", PlaceKind.STATION, ["01975"]),
        ("near Marburg", PlaceKind.STATION, ["03164"]),
        ("Munich", PlaceKind.STATION, ["03379"]),
        ("station 02564", PlaceKind.STATION, ["02564"]),
        ("France", PlaceKind.UNKNOWN, []),
        ("ham", PlaceKind.UNKNOWN, []),
    ],
)
def test_places_are_looked_up(words: str, kind: PlaceKind, stations: list[str]) -> None:
    place = find_place(words, f"Rain {words}?", STATIONS)
    assert (place.kind, [s.location_id for s in place.stations]) == (kind, stations)


def test_a_part_of_germany_is_not_taken_for_all_of_it() -> None:
    message = "How warm is northern Germany?"
    assert find_place("Germany", message, STATIONS).kind is PlaceKind.PART
    assert find_place("northern Germany", message, STATIONS).kind is PlaceKind.PART


def test_known_places_are_found_without_a_model() -> None:
    found = find_known_places("Compare Kiel, Munich and Saxony-Anhalt in the main", STATIONS)
    assert found == ["kiel", "munich", "saxony anhalt"]


def test_only_plain_replies_count_as_yes_or_no() -> None:
    assert is_yes("Yes, please!")
    assert is_yes("ok")
    assert is_no("No.")
    assert not is_yes("yes, but for Dresden")
    assert not is_no("not for Dresden")
