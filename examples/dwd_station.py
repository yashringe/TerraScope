"""Summarise one DWD station for one year. Usage: dwd_station.py STATION_ID YEAR."""

import sys
from datetime import date

from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import RetrievalRequest
from terrascope.providers.dwd import HOST, DwdDailyProvider, merge_releases
from terrascope.providers.http import HttpClient


def main(station: str, year: int) -> None:
    """Download, parse, merge and summarise."""
    period = DatePeriod(date(year, 1, 1), date(year + 1, 1, 1))
    with HttpClient(frozenset({HOST})) as http:
        provider = DwdDailyProvider(http)
        chunks = provider.plan(RetrievalRequest(station, period))
        tables = [provider.parse(provider.fetch(c), period).observations for c in chunks]
    table = tables[0] if len(tables) == 1 else merge_releases(*tables).observations

    frame = table.to_pandas()
    print(f"Station {station}, {year}: {period.days} days expected")
    for variable, rows in frame.groupby("variable"):
        values = rows["value"].dropna()
        total = f", sum {values.sum():.1f}" if variable == "precipitation_sum" else ""
        print(f"  {variable}: {len(values)} values, mean {values.mean():.2f}{total}")
        print(f"    first window {rows['interval_start'].min()}")
    print(provider.describe().attribution)


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
