"""Checks that NASA's live subset service still behaves as the recorded sample says."""

from datetime import date, timedelta

import pytest

from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import RetrievalRequest
from terrascope.providers.http import HttpClient
from terrascope.providers.vegetation import AQUA, HOST, SUOMI_NPP, VegetationProvider
from terrascope.providers.vegetation.products import Product
from terrascope.reference import states

pytestmark = pytest.mark.live


@pytest.mark.parametrize(
    ("product", "start"), [(AQUA, date(2020, 7, 19)), (SUOMI_NPP, date(2020, 7, 27))]
)
def test_a_summer_in_berlin(product: Product, start: date) -> None:
    period = DatePeriod(start, start + timedelta(days=16))
    with HttpClient(frozenset({HOST})) as http:
        provider = VegetationProvider(product, http, states)
        chunks = provider.plan(RetrievalRequest("DE-BE", period))
        reading = provider.read([provider.fetch(chunk) for chunk in chunks], period)
    index, area = reading.merged.observations.to_pylist()
    assert 0.4 < index["value"] < 0.8
    assert 0.5 < area["value"] <= 1
