"""What all reports share: the templates and the map of Germany."""

import math

from jinja2 import Environment, PackageLoader, StrictUndefined

from terrascope.reference import coastline

_WEST, _EAST, _SOUTH, _NORTH = 5.4, 15.6, 47.0, 55.3
HEIGHT = 640.0
_PER_DEGREE = HEIGHT / (_NORTH - _SOUTH)
_STRETCH = math.cos(math.radians((_SOUTH + _NORTH) / 2))
WIDTH = (_EAST - _WEST) * _PER_DEGREE * _STRETCH

# Station names come from a download. Escaping keeps them from being read as HTML.
templates = Environment(
    loader=PackageLoader("terrascope.reports"), autoescape=True, undefined=StrictUndefined
)


def project(longitude: float, latitude: float) -> tuple[float, float]:
    """Return the position on the map. One kilometre is equally long in both directions."""
    return (longitude - _WEST) * _PER_DEGREE * _STRETCH, (_NORTH - latitude) * _PER_DEGREE


def draw_coast() -> list[str]:
    """Return the points of each coast and border line."""
    return [
        " ".join("{:.1f},{:.1f}".format(*project(x, y)) for x, y in line) for line in coastline()
    ]
