"""Parser for DWD's list of all stations with daily values."""

import re
from dataclasses import dataclass

from terrascope.domain.errors import ParseError
from terrascope.domain.geography import STATE_AREAS_KM2

STATION_LIST = "KL_Tageswerte_Beschreibung_Stationen.txt"

_HEADER = ["Stations_id", "von_datum", "bis_datum", "Stationshoehe", "geoBreite", "geoLaenge"]
_LINE = re.compile(
    r"(?P<id>\d{5}) \d{8} \d{8}\s+(?P<elevation>-?\d+)\s+(?P<latitude>\d+\.\d+)"
    r"\s+(?P<longitude>\d+\.\d+)\s(?P<name>.+?)\s{2,}(?P<state>\S+)(\s+\S+)?\s*"
)


@dataclass(frozen=True, slots=True)
class ListedStation:
    """One entry of the list."""

    location_id: str
    name: str
    state: str
    latitude: float
    longitude: float
    elevation_m: float


def parse_station_list(content: bytes) -> dict[str, ListedStation]:
    """Return the stations by their ID.

    Raises:
        ParseError: If a line cannot be understood. Leaving it out would change the panel silently.
    """
    lines = content.decode("latin-1").splitlines()
    if not lines or lines[0].split()[: len(_HEADER)] != _HEADER:
        raise ParseError("the station list has an unexpected header")
    stations = {}
    for line in lines[2:]:
        match = _LINE.fullmatch(line)
        if match is None or match["state"] not in STATE_AREAS_KM2:
            raise ParseError(f"unreadable line in the station list: {line[:120].strip()!r}")
        stations[match["id"]] = ListedStation(
            location_id=match["id"],
            name=match["name"].strip(),
            state=match["state"],
            latitude=float(match["latitude"]),
            longitude=float(match["longitude"]),
            elevation_m=float(match["elevation"]),
        )
    return stations
