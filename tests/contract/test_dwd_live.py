"""Checks that the live DWD server still behaves as the recorded samples say."""

from datetime import date

import pytest

from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import RetrievalRequest
from terrascope.providers.dwd import HOST, DwdDailyProvider, merge_releases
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
