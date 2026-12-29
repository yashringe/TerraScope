"""What the dashboard calculates and draws, without a database."""

import re
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import pandas as pd
import pyarrow as pa
import pytest

from terrascope.analytics.change import TrendInputs, TrendResult
from terrascope.analytics.overview import (
    Overview,
    Place,
    PlaceData,
    Progress,
    StoredSource,
    Trend,
    summarise_series,
)
from terrascope.analytics.quality import check_quality
from terrascope.analytics.series import PeriodClass
from terrascope.domain.periods import DatePeriod
from terrascope.reports.dashboard import render_overview, render_place
from terrascope.reports.page import Scale
from tests.unit.test_alignment import HOUR, series

DAY = 24 * HOUR
VERSION, RUN = UUID(int=1), UUID(int=2)
HOSTILE = "<script>alert(1)</script>"
NOW = datetime(2026, 12, 29, tzinfo=UTC)


def days(first: str, last: str) -> pd.DatetimeIndex:
    return pd.date_range(first, last)


def make_daily() -> pa.Table:
    """Four years in which year and month can be read from the value. June 2022 is missing."""
    index = days("2020-01-01", "2023-12-31")
    temperature = [
        None if (day.year, day.month) == (2022, 6) else day.year - 2020 + day.month / 100
        for day in index
    ]
    return pa.concat_tables(
        [
            series("air_temperature_mean", "2020-01-01", DAY, temperature),
            series("precipitation_sum", "2020-01-01", DAY, [1.0] * len(index)),
        ]
    )


def test_years_and_months_are_the_ones_calculated_by_hand() -> None:
    temperature, rain = summarise_series(make_daily(), "a")
    # The mean of the twelve monthly values 0.01 to 0.12 is 0.065.
    expected = [(2020, 0.065), (2021, 1.065), (2023, 3.065)]
    assert [year for year, _ in temperature.years] == [year for year, _ in expected]
    assert [value for _, value in temperature.years] == pytest.approx([v for _, v in expected])
    assert temperature.incomplete_years == [2022]
    assert (temperature.months_used, temperature.months_expected) == (47, 48)
    # June 2022 is missing, and the other three years are 75%, less than the 80% that count.
    assert [month for month, _ in temperature.calendar] == [1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12]
    assert rain.years == [(2020, 366.0), (2021, 365.0), (2022, 365.0), (2023, 365.0)]
    assert dict(rain.calendar)[4] == 30.0


def test_hours_become_days_and_incomplete_days_are_left_out() -> None:
    hours = 24 * len(days("2023-01-01", "2023-12-31"))
    values: list[float | None] = [2.0] * hours
    values[:10] = [None] * 10
    table = pa.concat_tables(
        [
            series("air_temperature", "2023-01-01", HOUR, values),
            series("precipitation_sum", "2023-01-01", HOUR, [0.5] * hours),
        ]
    )
    temperature, rain = summarise_series(table, "a")
    assert temperature.variable == "air_temperature_mean"
    assert temperature.from_hours
    assert temperature.years == [(2023, pytest.approx(2.0))]
    assert rain.years == [(2023, pytest.approx(0.5 * hours))]


def test_the_vegetation_index_is_compared_in_the_growing_season() -> None:
    starts = pd.date_range("2022-01-01", "2023-12-31", freq="16D")
    values = [0.8 if 4 <= start.month <= 10 else 0.2 for start in starts]
    table = series("vegetation_index", "2022-01-01", 16 * DAY, values)
    (summary,) = summarise_series(table, "a")
    assert summary.months_expected == 14
    assert [year for year, _ in summary.years] == [2022, 2023]
    assert all(value > 0.7 for _, value in summary.years)
    assert len(summary.calendar) == 12


def test_a_series_without_any_value_is_shown_as_empty() -> None:
    table = series("air_temperature_mean", "2023-01-01", DAY, [None] * 40)
    (summary,) = summarise_series(table, "a")
    assert (summary.years, summary.calendar, summary.months_expected) == ([], [], 0)


def test_a_line_fills_the_axis_and_bars_start_at_zero() -> None:
    assert min(Scale([9.0, 11.0], 0, 100, zero=False).ticks) == 9.0
    assert min(Scale([9.0, 11.0], 0, 100).ticks) == 0.0
    flat = Scale([5.0, 5.0], 0, 100, zero=False)
    assert 0 <= flat(5.0) <= 100


SOURCE = StoredSource("dwd-daily-kl", VERSION, date(2020, 1, 1), date(2023, 12, 31))


def make_place(**changes: Any) -> Place:
    values: dict[str, Any] = {
        "location_id": "00123",
        "name": "Marburg",
        "state": "Hessen",
        "latitude": 50.8,
        "longitude": 8.8,
        "in_panel": True,
        "sources": [SOURCE],
    }
    return Place(**(values | changes))


def make_trend(change: float | None, low: float | None, high: float | None) -> Trend:
    inputs = TrendInputs(
        version_id=VERSION,
        location_id="00123",
        variable="air_temperature_mean",
        start=date(2015, 1, 1),
        end=date(2026, 1, 1),
    )
    result = TrendResult(
        unit="degC",
        per_decade=change,
        change=change,
        change_low=low,
        change_high=high,
        distinguishable_from_zero=None if low is None or high is None else low > 0 or high < 0,
        interannual_spread=None,
        period_class=PeriodClass.SHORT,
        months_used=132,
        months_expected=132,
        reason="only 3 months have a value" if change is None else None,
        warnings=[],
    )
    return Trend(RUN, "Marburg", inputs, result)


def make_overview(**changes: Any) -> Overview:
    values: dict[str, Any] = {
        "places": [make_place()],
        "study": None,
        "trends": [],
        "more_trends": False,
        "progress": [],
        "reports": [],
        "unfinished": {},
        "workers": 1,
    }
    return Overview(**(values | changes))


def rows_of(page: str) -> list[str]:
    return [re.sub(r"<[^>]+>", " ", row) for row in re.findall(r"<tr>.*?</tr>", page, re.DOTALL)]


def test_a_change_is_only_called_clear_if_its_interval_excludes_zero() -> None:
    trends = [
        make_trend(0.61, -0.64, 1.86),
        make_trend(1.5, 0.4, 2.6),
        make_trend(None, None, None),
    ]
    rows = [row for row in rows_of(render_overview(make_overview(trends=trends))) if "2015" in row]
    unclear, clear, unknown = rows
    assert "+0.61 °C (\N{MINUS SIGN}0.64 to +1.86)" in unclear
    assert unclear.split()[-2:] == ["not", "clear"]
    assert clear.split()[-2:] == ["+2.60)", "clear"]
    assert "No estimate: only 3 months have a value" in unknown
    assert "clear" not in unknown
    assert "Jan 2015 to Dec 2025" in clear


def test_an_empty_installation_says_how_to_start() -> None:
    page = render_overview(make_overview(places=[], workers=0))
    assert "Nothing is stored yet" in page
    assert "terrascope demo" in page
    assert "Nothing new is calculated until one starts" in page
    assert "<svg" not in page


def test_a_paused_download_is_explained() -> None:
    waiting = {"waiting": 30, "failed": 2}
    progress = [Progress("era5-hourly", "2015-01-01", "2026-01-01", 16, 48, waiting)]
    page = render_overview(make_overview(progress=progress, unfinished={"waiting": 30}))
    assert "16 of 48" in page
    assert "30 paused until the provider allows more, 2 failed" in page


def test_a_place_without_a_position_is_listed_but_not_on_the_map() -> None:
    page = render_overview(make_overview(places=[make_place(latitude=None, longitude=None)]))
    assert "Map of the places" not in page
    assert f'<a href="/data/{VERSION}">DWD station</a>' in page


def make_data(**changes: Any) -> PlaceData:
    table = make_daily()
    values: dict[str, Any] = {
        "place": make_place(),
        "source": SOURCE,
        "attribution": "Source: test",
        "is_synthetic": False,
        "run_id": RUN,
        "created_at": NOW,
        "series": summarise_series(table, "a"),
        "quality": check_quality(table, DatePeriod(date(2020, 1, 1), date(2024, 1, 1))),
        "warnings": [],
        "trends": [],
        "downloads": [{"url": "https://example.invalid", "retrieved_at": NOW, "sha256": "a" * 64}],
    }
    return PlaceData(**(values | changes))


def test_a_missing_year_is_a_gap_in_the_line_and_named() -> None:
    page = render_place(make_data())
    assert "Not shown, because months are missing: 2022" in page
    first_chart = page[page.index("<svg") : page.index("</svg>")]
    assert first_chart.count("<polyline") == 2
    assert "<title>2021: 1.1 °C</title>" in first_chart
    assert "2022:" not in first_chart
    assert "1,431 of 1,461 (97.9%)" in page


def test_the_page_warns_about_artificial_data_and_changed_methods() -> None:
    page = render_place(make_data(is_synthetic=True, warnings=["The station moved on 2021-05-01."]))
    assert "They were not measured" in page
    assert "The station moved on 2021-05-01." in page
    plain = render_place(make_data())
    assert "They were not measured" not in plain
    assert "could look like a change of the weather" not in plain


def test_hostile_names_stay_text_on_both_pages() -> None:
    place = make_place(name=HOSTILE, state=HOSTILE, location_id='"><img src=x>')
    pages = [
        render_overview(make_overview(places=[place])),
        render_place(make_data(place=place, warnings=[HOSTILE], attribution=HOSTILE)),
    ]
    for page in pages:
        assert HOSTILE not in page
        assert "<img" not in page
        assert "&lt;script&gt;" in page
