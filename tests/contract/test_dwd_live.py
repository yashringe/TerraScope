"""Checks that the live DWD server still behaves as the recorded samples say."""

from datetime import date

import pytest

from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import RetrievalRequest
from terrascope.providers.dwd import HOST, DwdDailyProvider, merge_releases, parse_station_list
from terrascope.providers.http import HttpClient

pytestmark = pytest.mark.live


def test_station_near_marburg() -> None:
    period = DatePeriod(date(2025, 1, 1), date.today())
    with HttpClient(frozenset({HOST})) as http:
        provider = DwdDailyProvider(http)
        chunks = provider.plan(RetrievalRequest("03164", period))
        assert [chunk.role for chunk in chunks] == ["historical", "recent"]
        historical, recent = (provider.parse(provider.fetch(c), period) for c in chunks)
    merged = merge_releases(historical.observations, recent.observations)
    assert merged.replaced_rows > 0
    assert merged.observations.num_rows > 2 * 350


def test_the_station_list_and_the_listing_fit_together() -> None:
    with HttpClient(frozenset({HOST})) as http:
        provider = DwdDailyProvider(http)
        chunk, archives = provider.plan_screening(DatePeriod(date(1991, 1, 1), date(2026, 1, 1)))
        stations = parse_station_list(provider.fetch(chunk).content)
    assert len(archives) > 500
    assert {archive.location_id for archive in archives} <= stations.keys()
