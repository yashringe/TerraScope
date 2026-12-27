import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from terrascope.domain.errors import (
    ParseError,
    PermanentProviderError,
    ProviderPausedError,
    TransientProviderError,
)
from terrascope.domain.geography import Point
from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import RetrievalRequest
from terrascope.providers.http import HttpClient
from terrascope.providers.openmeteo import HOST, OpenMeteoProvider
from terrascope.providers.openmeteo.parser import PRECIPITATION, TEMPERATURE, parse_answer

SAMPLE = Path(__file__).parents[2] / "data/samples/openmeteo/03164_2021-07-13.json"
PERIOD = DatePeriod(date(2021, 7, 13), date(2021, 7, 16))
PLACE = Point(50.8492, 8.7746)
NOW = datetime(2026, 12, 27, 22, 0, tzinfo=UTC)


def provider(answer: httpx.Response | None = None) -> OpenMeteoProvider:
    transport = httpx.MockTransport(lambda _: answer or httpx.Response(200))
    client = HttpClient(frozenset({HOST}), client=httpx.Client(transport=transport), max_attempts=1)
    return OpenMeteoProvider(client, now=lambda: NOW)


def request(start: date, end: date, **changes: Any) -> RetrievalRequest:
    values = {"location_id": "03164", "period": DatePeriod(start, end), "point": PLACE}
    return RetrievalRequest(**(values | changes))


def test_the_recorded_answer_is_read_completely() -> None:
    source = json.loads(SAMPLE.read_bytes())["hourly"]
    table = parse_answer(SAMPLE.read_bytes(), "03164", PERIOD).to_pylist()
    temperature = [row for row in table if row["variable"] == "air_temperature"]
    rain = [row for row in table if row["variable"] == "precipitation_sum"]
    assert [row["value"] for row in temperature] == source[TEMPERATURE][:72]
    # The sum at 01:00 belongs to the hour that starts at 00:00.
    assert [row["value"] for row in rain] == source[PRECIPITATION][1:73]
    for rows in (temperature, rain):
        assert rows[0]["interval_start"] == datetime(2021, 7, 13, tzinfo=UTC)
        assert rows[-1]["interval_end"] == datetime(2021, 7, 16, tzinfo=UTC)
        assert {row["interval_end"] - row["interval_start"] for row in rows} == {timedelta(hours=1)}
        assert {row["quality"] for row in rows} == {"unchecked"}


def changed(**changes: Any) -> bytes:
    answer = json.loads(SAMPLE.read_bytes())
    for name, value in changes.items():
        part, _, key = name.partition("__")
        if key:
            answer[part][key] = value
        else:
            answer[part] = value
    return json.dumps(answer).encode()


def test_a_value_that_does_not_exist_yet_stays_visible() -> None:
    values = [None, *json.loads(SAMPLE.read_bytes())["hourly"][TEMPERATURE][1:]]
    table = parse_answer(changed(**{f"hourly__{TEMPERATURE}": values}), "a", PERIOD).to_pylist()
    first = next(row for row in table if row["variable"] == "air_temperature")
    assert (first["value"], first["quality"]) == (None, "missing")
    assert len(table) == 2 * 72


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"<html>", "unreadable answer"),
        (b"[]", "unreadable answer"),
        (changed(utc_offset_seconds=3600), "not UTC"),
        (changed(**{f"hourly_units__{TEMPERATURE}": "°F"}), "unit '°F'"),
        (changed(**{f"hourly_units__{PRECIPITATION}": "inch"}), "unit 'inch'"),
        (changed(**{f"hourly__{PRECIPITATION}": [0.0]}), "wrong length"),
        (changed(**{f"hourly__{PRECIPITATION}": None}), "is absent"),
        (changed(**{f"hourly__{TEMPERATURE}": ["warm"] * 96}), "other than numbers"),
        (changed(hourly__time=["2024-12-29T00:00", "2024-12-29T02:00"]), "complete and in order"),
        (changed(hourly__time=[]), "complete and in order"),
    ],
)
def test_an_unexpected_answer_is_refused(content: bytes, message: str) -> None:
    with pytest.raises(ParseError, match=message):
        parse_answer(content, "03164", PERIOD)


def test_a_plan_has_one_download_for_each_year() -> None:
    chunks = provider().plan(request(date(2024, 7, 1), date(2026, 12, 1)))
    assert [chunk.role for chunk in chunks] == ["2024", "2025", "2026"]
    urls = [httpx.URL(chunk.url).params for chunk in chunks]
    assert [(url["start_date"], url["end_date"]) for url in urls] == [
        ("2024-07-01", "2024-12-31"),
        ("2025-01-01", "2025-12-31"),
        ("2026-01-01", "2026-12-01"),
    ]
    assert urls[0]["elevation"] == "nan"
    assert chunks[1].cost == pytest.approx(365 / 14)
    assert [chunk.is_final for chunk in chunks] == [True, True, False]


def test_the_years_of_a_plan_give_every_hour_once() -> None:
    """The rain of the last hour of a year is stated at midnight, in the next file."""
    source = provider()
    period = DatePeriod(date(2023, 12, 31), date(2025, 1, 2))
    parsed = []
    for chunk in source.plan(request(period.start, period.end)):
        params = httpx.URL(chunk.url).params
        first = datetime.fromisoformat(params["start_date"])
        days = (datetime.fromisoformat(params["end_date"]) - first).days + 1
        times = [f"{first + timedelta(hours=h):%Y-%m-%dT%H:%M}" for h in range(24 * days)]
        hourly = {"time": times, TEMPERATURE: [1.0] * len(times), PRECIPITATION: [1.0] * len(times)}
        parsed.append(
            parse_answer(changed(hourly=hourly), "03164", period),
        )
    frame = source.combine(parsed).observations.to_pandas()
    for _, rows in frame.groupby("variable"):
        assert len(rows) == period.days * 24
        assert not rows["interval_start"].duplicated().any()


@pytest.mark.parametrize(
    ("wanted", "message"),
    [
        (request(date(2024, 1, 1), date(2025, 1, 1), point=None), "latitude"),
        (request(date(1949, 1, 1), date(1950, 1, 1)), "no data before"),
        (request(date(2026, 1, 1), date(2026, 12, 28)), "in the past"),
        (request(date(2024, 1, 1), date(2025, 1, 1), location_id="a/b"), "location ID"),
    ],
)
def test_impossible_requests_are_refused(wanted: RetrievalRequest, message: str) -> None:
    with pytest.raises(PermanentProviderError, match=message):
        provider().check(wanted)


def fetch(status: int, reason: str) -> None:
    source = provider(httpx.Response(status, json={"error": True, "reason": reason}))
    [chunk] = source.plan(request(date(2024, 1, 1), date(2024, 2, 1)))
    source.fetch(chunk)


def test_a_used_up_limit_pauses_until_it_is_renewed() -> None:
    with pytest.raises(ProviderPausedError) as daily:
        fetch(429, "Daily API request limit exceeded. Please try again tomorrow.")
    assert daily.value.seconds == 2 * 3600 + 300
    with pytest.raises(ProviderPausedError) as hourly:
        fetch(429, "Hourly API request limit exceeded. Please try again in the next hour.")
    assert hourly.value.seconds == 3600


@pytest.mark.parametrize("reason", ["Too many concurrent requests", "Minutely limit exceeded"])
def test_short_limits_are_ordinary_retries(reason: str) -> None:
    with pytest.raises(TransientProviderError) as error:
        fetch(429, reason)
    assert error.value.status == 429
    assert reason in str(error.value)
