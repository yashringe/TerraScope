from datetime import date

import httpx
import pytest

from terrascope.domain.errors import ParseError, PermanentProviderError
from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import Provider, RetrievalRequest
from terrascope.providers.dwd.provider import HOST, DwdDailyProvider
from terrascope.providers.http import HttpClient


def entry(name: str, size: int) -> str:
    return f'<a href="{name}">{name}</a>     17-Jun-2026 10:15:06      {size}\n'


LISTINGS = {
    "historical": entry("tageswerte_KL_03164_19460101_20251231_hist.zip", 521467)
    + entry("tageswerte_KL_00001_19370101_19860630_hist.zip", 1000),
    "recent": entry("tageswerte_KL_03164_akt.zip", 31906)
    + entry("tageswerte_KL_20278_akt.zip", 2000),
}


def make_provider(content: bytes = b"", listings: dict[str, str] = LISTINGS) -> DwdDailyProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        parts = request.url.path.rstrip("/").split("/")
        if parts[-1] in listings:
            return httpx.Response(200, text=listings[parts[-1]])
        return httpx.Response(200, content=content)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return DwdDailyProvider(HttpClient(frozenset({HOST}), client=client))


def roles(station: str, start: date, end: date) -> list[str]:
    request = RetrievalRequest(station, DatePeriod(start, end))
    return [chunk.role for chunk in make_provider().plan(request)]


@pytest.mark.parametrize(
    ("station", "start", "end", "expected"),
    [
        ("03164", date(2015, 1, 1), date(2026, 1, 1), ["historical"]),
        ("03164", date(2015, 1, 1), date(2026, 1, 2), ["historical", "recent"]),
        ("03164", date(2026, 1, 1), date(2026, 6, 1), ["recent"]),
        ("20278", date(2026, 3, 1), date(2026, 6, 1), ["recent"]),
    ],
)
def test_plan_downloads_only_what_the_period_needs(
    station: str, start: date, end: date, expected: list[str]
) -> None:
    assert roles(station, start, end) == expected


def test_plan_reports_size() -> None:
    request = RetrievalRequest("03164", DatePeriod(date(2015, 1, 1), date(2016, 1, 1)))
    assert make_provider().plan(request)[0].estimated_bytes == 521467


@pytest.mark.parametrize("station", ["00001", "99999"])
def test_station_without_data_in_the_period(station: str) -> None:
    with pytest.raises(PermanentProviderError, match="no file"):
        roles(station, date(2015, 1, 1), date(2016, 1, 1))


@pytest.mark.parametrize("station", ["3164", "../..", "03164\n", "٠٣١٦٤"])
def test_malformed_station_id(station: str) -> None:
    with pytest.raises(PermanentProviderError, match="five digits"):
        roles(station, date(2015, 1, 1), date(2016, 1, 1))


def test_changed_listing_format_is_an_error() -> None:
    request = RetrievalRequest("03164", DatePeriod(date(2015, 1, 1), date(2016, 1, 1)))
    with pytest.raises(ParseError, match="unexpected format"):
        make_provider(listings={"historical": "<html>new design</html>"}).plan(request)


def test_fetch_then_parse(historical_sample: bytes) -> None:
    provider: Provider = make_provider(historical_sample)
    period = DatePeriod(date(2025, 7, 1), date(2025, 8, 1))
    raw = provider.fetch(provider.plan(RetrievalRequest("03164", period))[0])
    assert len(raw.sha256) == 64
    assert raw.retrieved_at.tzinfo is not None
    assert provider.parse(raw, period).observations.num_rows == 2 * 31
    assert set(provider.describe().variables) == {"air_temperature_mean", "precipitation_sum"}
