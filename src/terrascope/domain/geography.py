"""Places, distances and the German states."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

_EARTH_RADIUS_KM = 6371.0088

MOVE_KM = 0.1
MOVE_ELEVATION_M = 5.0

STATE_AREAS_KM2 = {
    "Baden-Württemberg": 35_747.85,
    "Bayern": 70_541.77,
    "Berlin": 891.12,
    "Brandenburg": 29_654.36,
    "Bremen": 419.61,
    "Hamburg": 755.09,
    "Hessen": 21_115.64,
    "Mecklenburg-Vorpommern": 23_294.83,
    "Niedersachsen": 47_709.90,
    "Nordrhein-Westfalen": 34_112.65,
    "Rheinland-Pfalz": 19_857.96,
    "Saarland": 2_572.01,
    "Sachsen": 18_449.86,
    "Sachsen-Anhalt": 20_554.84,
    "Schleswig-Holstein": 15_804.31,
    "Thüringen": 16_202.39,
}
"""Reference year 2023. Source: Statistische Ämter des Bundes und der Länder,
https://www.statistikportal.de/de/bevoelkerung/flaeche-und-bevoelkerung"""


type Ring = tuple[tuple[float, float], ...]
"""Longitude and latitude of each corner. The last one is the first one again."""


@dataclass(frozen=True, slots=True)
class Region:
    """An area with a name. Each polygon is an outline, followed by its holes."""

    region_id: str
    name: str
    polygons: tuple[tuple[Ring, ...], ...]
    source: str


@dataclass(frozen=True, slots=True, order=True)
class Point:
    """A position in degrees (EPSG:4326)."""

    latitude: float
    longitude: float

    def __post_init__(self) -> None:
        if not (-90 <= self.latitude <= 90 and -180 <= self.longitude <= 180):
            raise ValueError(f"not a position on Earth: {self.latitude}, {self.longitude}")


def distance_km(a: Point, b: Point) -> float:
    """Return the great-circle distance."""
    lat_a, lat_b = math.radians(a.latitude), math.radians(b.latitude)
    half = (
        math.sin((lat_b - lat_a) / 2) ** 2
        + math.cos(lat_a)
        * math.cos(lat_b)
        * math.sin(math.radians(b.longitude - a.longitude) / 2) ** 2
    )
    return 2 * _EARTH_RADIUS_KM * math.asin(math.sqrt(half))


def has_moved(before: Point, after: Point, elevation_change_m: float) -> bool:
    """Whether a station really moved. Smaller differences are corrections of its coordinates."""
    return distance_km(before, after) >= MOVE_KM or abs(elevation_change_m) >= MOVE_ELEVATION_M


def distance_to_lines_km(point: Point, lines: Sequence[Sequence[tuple[float, float]]]) -> float:
    """Return the distance to the nearest line. Corners are longitude and latitude.

    The surroundings of the point are treated as flat. Within 100 km, that changes the result by
    less than 2%.
    """
    per_degree = math.radians(1) * _EARTH_RADIUS_KM
    scale = per_degree * math.cos(math.radians(point.latitude))
    nearest = math.inf
    for line in lines:
        corners = [
            ((x - point.longitude) * scale, (y - point.latitude) * per_degree) for x, y in line
        ]
        for start, end in pairwise(corners):
            nearest = min(nearest, _distance_to_segment(start, end))
    return nearest


def _distance_to_segment(start: tuple[float, float], end: tuple[float, float]) -> float:
    """Return the distance of the origin to a segment."""
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = dx * dx + dy * dy
    along = 0.0 if length == 0 else -(start[0] * dx + start[1] * dy) / length
    along = min(1.0, max(0.0, along))
    return math.hypot(start[0] + along * dx, start[1] + along * dy)


def is_inside(point: Point, rings: Sequence[Sequence[tuple[float, float]]]) -> bool:
    """Whether a point is inside any area. A hole counts as outside.

    A line from the point to the east crosses the edges an odd number of times if it is inside.
    """
    crossings = 0
    for ring in rings:
        for (x1, y1), (x2, y2) in pairwise(ring):
            if (y1 > point.latitude) != (y2 > point.latitude):
                crossing = x1 + (point.latitude - y1) * (x2 - x1) / (y2 - y1)
                crossings += crossing > point.longitude
    return crossings % 2 == 1
