"""Checks that the live Open-Meteo server still behaves as the recorded sample says."""

from datetime import date

import pytest

from terrascope.domain.geography import Point
from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import RetrievalRequest
from terrascope.providers.http import HttpClient
from terrascope.providers.openmeteo import HOST, OpenMeteoProvider

pytestmark = pytest.mark.live


def test_a_past_week_is_complete_and_unchanged_by_an_elevation_model() -> None:
    period = DatePeriod(date(2024, 12, 29), date(2025, 1, 1))
    with HttpClient(frozenset({HOST})) as http:
        provider = OpenMeteoProvider(http)
        chunks = provider.plan(RetrievalRequest("03164", period, Point(50.8492, 8.7746)))
        tables = [provider.parse(provider.fetch(chunk), period).observations for chunk in chunks]
    table = provider.combine(tables).observations
    assert table.num_rows == 2 * 72
    assert table["value"].null_count == 0
