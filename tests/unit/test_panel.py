import math
from datetime import date
from uuid import UUID

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
from pydantic import ValidationError

from terrascope.analytics.panel import (
    Band,
    Criteria,
    Record,
    Station,
    apportion,
    band_of,
    classify_climate,
    find_reasons,
    measure_record,
    select_panel,
)
from terrascope.domain.errors import ParseError
from terrascope.domain.geography import (
    STATE_AREAS_KM2,
    Point,
    distance_km,
    distance_to_lines_km,
    has_moved,
    is_inside,
)
from terrascope.domain.observations import to_observation_table
from terrascope.domain.periods import DatePeriod
from terrascope.providers.dwd import parse_station_list
from terrascope.reference import coastline, urban_areas
from terrascope.reports.panel import render_panel

STATES = list(STATE_AREAS_KM2)


def station(number: int, state: str = "Bayern", **changes: object) -> Station:
    values = {
        "location_id": f"{number:05}",
        "name": f"Station {number}",
        "state": state,
        "latitude": 48.0 + number % 50 / 20,
        "longitude": 9.0 + number % 7 / 2,
        "elevation_m": 100.0,
        "band": Band.LOW,
        "records": {
            "air_temperature_mean": Record(completeness=1.0, longest_gap_days=0),
            "precipitation_sum": Record(completeness=1.0, longest_gap_days=0),
        },
        "relocations": 0,
        "elevation_change_m": 0.0,
        "coastal": False,
        "urban": False,
        "climate": "C, mild winter, warm summer",
        "rejected_because": [],
    }
    return Station.model_validate(values | changes)


def network() -> list[Station]:
    return [station(index, STATES[index % 16]) for index in range(160)]


def test_distances_match_known_places() -> None:
    marburg, berlin = Point(50.81, 8.77), Point(52.52, 13.405)
    assert distance_km(marburg, berlin) == pytest.approx(370, abs=5)
    assert distance_to_lines_km(Point(53.87, 8.71), coastline()) < 5  # Cuxhaven
    assert distance_to_lines_km(marburg, coastline()) > 250
    assert is_inside(Point(52.5, 13.4), urban_areas())
    assert not is_inside(Point(51.72, 10.61), urban_areas())  # the Brocken region


def test_a_hole_in_an_area_is_outside() -> None:
    outer = [(0.0, 0.0), (0.0, 4.0), (4.0, 4.0), (4.0, 0.0), (0.0, 0.0)]
    hole = [(1.0, 1.0), (1.0, 3.0), (3.0, 3.0), (3.0, 1.0), (1.0, 1.0)]
    assert is_inside(Point(0.5, 0.5), [outer, hole])
    assert not is_inside(Point(2.0, 2.0), [outer, hole])


def test_a_corrected_coordinate_is_no_move() -> None:
    before = Point(50.0, 8.0)
    assert not has_moved(before, Point(50.0001, 8.0001), 1.0)
    assert has_moved(before, Point(50.002, 8.0), 0.0)
    assert has_moved(before, before, -5.0)


def test_shares_follow_the_sainte_lague_method() -> None:
    # The ten largest of 5300/1, 5300/3, ..., 2400/1, ... The last one is 5300/11 = 481.8,
    # just ahead of 2400/5 = 480.
    weights = {"a": 5300.0, "b": 2400.0, "c": 2300.0}
    many = dict.fromkeys(weights, 99)
    assert apportion(10, weights, many) == {"a": 6, "b": 2, "c": 2}
    assert apportion(10, weights, many | {"a": 2}) == {"a": 2, "b": 4, "c": 4}
    assert apportion(3, weights | {"d": 0.1}, many | {"b": 0, "d": 1}) == {
        "a": 1,
        "b": 0,
        "c": 1,
        "d": 1,
    }


def test_every_state_is_represented_and_the_weights_add_up() -> None:
    panel = select_panel(network(), Criteria())
    assert len(panel.members) == 48
    assert {member.state for member in panel.members} == set(STATES)
    assert math.fsum(member.weight for member in panel.members) == pytest.approx(1.0)
    bayern = math.fsum(m.weight for m in panel.members if m.state == "Bayern")
    assert bayern == pytest.approx(STATE_AREAS_KM2["Bayern"] / sum(STATE_AREAS_KM2.values()))


def test_the_order_of_the_input_does_not_matter() -> None:
    assert select_panel(network(), Criteria()) == select_panel(network()[::-1], Criteria())


def test_completeness_comes_before_moves_and_moves_before_distance() -> None:
    def rank(**changes: object) -> list[str]:
        stations = [station(1, latitude=48.0), station(2, latitude=48.01), station(3, **changes)]
        others = [station(10 + i, state) for i, state in enumerate(STATES) if state != "Bayern"]
        panel = select_panel([*stations, *others], Criteria(size=17))
        return sorted(m.location_id for m in panel.members if m.state == "Bayern")

    assert rank(latitude=54.0) == ["00001", "00003"]
    assert rank(latitude=54.0, relocations=1) == ["00001", "00002"]
    worse = {"air_temperature_mean": Record(completeness=0.96, longest_gap_days=0)}
    assert rank(latitude=54.0, records=worse) == ["00001", "00002"]


def test_missing_states_and_thin_groups_are_named() -> None:
    stations = [
        s.model_copy(update={"rejected_because": ["reason"]}) if s.state == "Saarland" else s
        for s in network()
    ]
    panel = select_panel(stations, Criteria())
    assert panel.states_without_station == ["Saarland"]
    assert any("No station fulfils the criteria in Saarland" in text for text in panel.warnings)
    assert any("Bremen (1)" in text for text in panel.warnings)
    [saarland] = [group for group in panel.groups if group.value == "Saarland"]
    assert (saarland.panel, saarland.active, saarland.thin) == (0, 10, True)
    small = select_panel(stations[:20], Criteria())
    assert any("of 48 stations could be chosen" in text for text in small.warnings)


def test_reasons_name_every_failed_criterion() -> None:
    records = {
        "a": Record(completeness=0.9499, longest_gap_days=32),
        "b": Record(completeness=0.95, longest_gap_days=31),
    }
    assert find_reasons(records, 50.1, Criteria()) == [
        "a: 95.0% complete",
        "a: gap of 32 days",
        "moved by 50 m in elevation",
    ]
    assert find_reasons({"b": records["b"]}, 50.0, Criteria()) == []


def daily(values: np.ndarray, first: str = "1990-12-31 23:00") -> pa.Table:
    start = pd.date_range(first, periods=len(values), freq="D", tz="UTC", unit="us")
    frame = pd.DataFrame(
        {
            "location_id": "a",
            "variable": "air_temperature_mean",
            "interval_start": start,
            "interval_end": start + pd.Timedelta(days=1),
            "value": values,
            "quality": np.where(np.isnan(values), "missing", "ok"),
            "source_flag": None,
        }
    )
    return to_observation_table(frame)


def test_gaps_at_both_ends_of_the_period_count() -> None:
    values = np.full(100, 1.0)
    values[:10] = values[50:55] = values[80:] = np.nan
    period = DatePeriod(date(1991, 1, 1), date(1991, 4, 11))
    assert measure_record(daily(values), "air_temperature_mean", period) == Record(
        completeness=0.65, longest_gap_days=20
    )
    assert measure_record(daily(values), "precipitation_sum", period) == Record(
        completeness=0.0, longest_gap_days=100
    )


@pytest.mark.parametrize(
    ("middle", "swing", "expected"),
    [
        (10.0, 8.0, "C, mild winter, warm summer"),
        (8.0, 10.0, "D, cold winter, warm summer"),
        (4.0, 9.0, "D, cold winter, cool summer"),
        (0.0, 8.0, "E, no month above 10 °C"),
        (14.0, 10.0, "C, mild winter, hot summer"),
    ],
)
def test_climate_classes(middle: float, swing: float, expected: str) -> None:
    days = np.arange(365 * 12)
    values = middle - swing * np.cos(2 * np.pi * (days - 15) / 365.25)
    assert classify_climate(daily(values)) == expected
    assert classify_climate(daily(values[: 365 * 8])) == "unknown"


def test_bands_have_exact_limits() -> None:
    assert [band_of(x) for x in (199.9, 200, 500, 500.1)] == [
        Band.LOW,
        Band.MIDDLE,
        Band.MIDDLE,
        Band.HIGH,
    ]


def test_a_panel_smaller_than_the_number_of_states_is_refused() -> None:
    with pytest.raises(ValidationError):
        Criteria(size=15)
    with pytest.raises(ValidationError, match="must be before"):
        Criteria(start=date(2026, 1, 1))


HEADER = "Stations_id von_datum bis_datum Stationshoehe geoBreite geoLaenge Stationsname Bundesland"
LINE = (
    "03164 19460101 20251231            187     50.8492    8.7745"
    " Cölbe, Kr. Marburg-Biedenkopf            Hessen"
    "                                   Frei"
)


def test_the_station_list_is_read_strictly() -> None:
    content = "\r\n".join([HEADER, "----", LINE]).encode("latin-1")
    [found] = parse_station_list(content).values()
    assert (found.name, found.state) == ("Cölbe, Kr. Marburg-Biedenkopf", "Hessen")
    assert (found.latitude, found.longitude, found.elevation_m) == (50.8492, 8.7745, 187.0)
    for broken in (LINE.replace("Hessen", "Tirol "), LINE[:60], "x" + LINE):
        with pytest.raises(ParseError, match="unreadable line"):
            parse_station_list("\r\n".join([HEADER, "----", broken]).encode("latin-1"))
    with pytest.raises(ParseError, match="header"):
        parse_station_list(b"<html>")


def test_a_hostile_station_name_stays_text() -> None:
    evil = '"><script>alert(1)</script>'
    stations = [s.model_copy(update={"name": evil}) for s in network()]
    stations[0] = stations[0].model_copy(update={"rejected_because": [f"a: {evil}"]})
    page = render_panel(UUID(int=0), select_panel(stations, Criteria()))
    assert "<script" not in page
    assert "&lt;script&gt;" in page


def test_the_columns_of_the_report_do_not_depend_on_the_order_in_the_database() -> None:
    """PostgreSQL returns the keys of an object in its own order."""
    records = {
        "precipitation_sum": Record(completeness=0.96, longest_gap_days=0),
        "air_temperature_mean": Record(completeness=0.99, longest_gap_days=0),
    }
    stations = [s.model_copy(update={"records": records}) for s in network()]
    page = render_panel(UUID(int=0), select_panel(stations, Criteria()))
    assert '<td class="number">99.0%</td><td class="number">96.0%</td>' in page


def test_the_report_names_every_chosen_and_rejected_station() -> None:
    stations = network()
    stations[3] = stations[3].model_copy(
        update={"rejected_because": ["precipitation_sum: gap of 40 days"]}
    )
    panel = select_panel(stations, Criteria())
    page = render_panel(UUID(int=0), panel)
    assert all(f"<td>{member.location_id}</td>" in page for member in panel.members)
    assert "precipitation_sum: gap of 40 days" in page
    assert "precipitation_sum: gap too long" in page
