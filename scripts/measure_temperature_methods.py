"""Measure how much DWD's change of the daily mean temperature in April 2001 matters.

Until March 2001, most stations calculated the mean from three readings: (T07 + T14 + 2 x T21) / 4.
Since then, it is the mean of the hourly values. Both are calculated here from the same hourly
values, so their difference comes from the method alone.

Usage: uv run python scripts/measure_temperature_methods.py 00433 03631 05371
"""

import io
import re
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from terrascope.providers.dwd import HOST
from terrascope.providers.http import HttpClient

FOLDER = (
    f"https://{HOST}/climate_environment/CDC/observations_germany/climate/hourly"
    "/air_temperature/historical/"
)
FIRST, LAST = "1996-01-01", "2025-12-31"


def compare(content: bytes) -> pd.DataFrame:
    """Return both means for each day with 24 hourly values."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        [name] = [name for name in archive.namelist() if name.startswith("produkt")]
        frame = pd.read_csv(
            archive.open(name),
            sep=";",
            skipinitialspace=True,
            usecols=["MESS_DATUM", "TT_TU"],
            dtype={"MESS_DATUM": str},
        )
    hours = pd.to_datetime(frame["MESS_DATUM"], format="%Y%m%d%H")
    values = frame["TT_TU"].where(frame["TT_TU"] > -999)
    table = values.groupby([hours.dt.normalize(), hours.dt.hour]).first().unstack()
    table = table.loc[FIRST:LAST].dropna()
    # The readings were at 07:30, 14:30 and 21:30 CET, which is half an hour before 07, 14 and 21
    # UTC. The mean of the two neighbouring hours stands for the reading between them.
    morning, afternoon, evening = ((table[h] + table[h + 1]) / 2 for h in (6, 13, 20))
    return pd.DataFrame(
        {"old": (morning + afternoon + 2 * evening) / 4, "new": table.mean(axis="columns")}
    )


def main() -> None:
    """Print the difference between the methods by month."""
    stations = sys.argv[1:]
    with HttpClient(frozenset({HOST})) as http:
        listing = http.get(FOLDER).decode("latin-1")
        names = [
            re.search(rf'href="(stundenwerte_TU_{station}_\d+_\d+_hist\.zip)"', listing)
            for station in stations
        ]
        for station, name in zip(stations, names, strict=True):
            if name is None:
                raise SystemExit(f"DWD has no hourly temperatures for {station}")
        with ThreadPoolExecutor(4) as pool:
            contents = list(pool.map(http.get, [FOLDER + name[1] for name in names if name]))
    columns = {}
    for station, content in zip(stations, contents, strict=True):
        means = compare(content)
        difference = means["new"] - means["old"]
        by_month = difference.groupby(difference.index.month).mean()
        columns[station] = [*by_month, difference.mean(), len(difference)]
    result = pd.DataFrame(columns, index=[*range(1, 13), "all", "days"]).T
    print(f"New minus old method in degC, {FIRST} to {LAST}")
    print(result.round(2).to_string())
    print(result.drop(columns="days").agg(["mean", "min", "max"]).round(2).to_string())


if __name__ == "__main__":
    main()
