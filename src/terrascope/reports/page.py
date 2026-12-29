"""What all pages share: the templates, the words, the axes and the map of Germany."""

import math
from collections.abc import Sequence
from dataclasses import dataclass

from jinja2 import Environment, PackageLoader, StrictUndefined

from terrascope.domain.variables import (
    AIR_TEMPERATURE_MEAN,
    PRECIPITATION_SUM,
    VEGETATION_INDEX,
)
from terrascope.reference import coastline, states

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


def draw_states() -> list[str]:
    """Return the points of the outline of each part of each state."""
    return [
        " ".join("{:.1f},{:.1f}".format(*project(x, y)) for x, y in polygon[0])
        for state in states().values()
        for polygon in state.polygons
    ]


@dataclass(frozen=True, slots=True)
class Words:
    """How a report names a variable and its values."""

    title: str
    change: str
    unit: str
    """Of yearly values. Empty for an index."""

    month_unit: str
    digits: int
    rise: str
    fall: str
    """Colours of a rise and a fall. Red means warmer, and blue means wetter."""


WORDS = {
    AIR_TEMPERATURE_MEAN.name: Words(
        "Temperature", "Observed temperature change", "°C", "°C", 2, "red", "blue"
    ),
    PRECIPITATION_SUM.name: Words(
        "Precipitation",
        "Observed precipitation change",
        "mm per year",
        "mm per month",
        0,
        "blue",
        "red",
    ),
    VEGETATION_INDEX.name: Words(
        "Vegetation index", "Observed change of the vegetation index", "", "", 3, "blue", "red"
    ),
}


class Scale:
    """Turns values into positions.

    Args:
        values: What must fit on the axis.
        start: Position of the lowest tick.
        end: Position of the highest tick.
        zero: Whether the axis must contain zero. Bars need that, and lines do not.
    """

    def __init__(
        self, values: Sequence[float], start: float, end: float, *, zero: bool = True
    ) -> None:
        shown = [0.0, *values] if zero else values
        low, high = min(shown), max(shown)
        step = _round_step((high - low) / 5)
        self._low = math.floor(low / step) * step
        self._high = math.ceil(high / step) * step
        self._start, self._end = start, end
        if self._low == self._high:
            self._high += step
        count = round((self._high - self._low) / step)
        self.digits = max(0, -math.floor(math.log10(step) + 1e-9))
        self.ticks = [self._low + number * step for number in range(count + 1)]

    def __call__(self, value: float) -> float:
        """Return the position of a value."""
        share = (value - self._low) / (self._high - self._low)
        return self._start + share * (self._end - self._start)

    def labels(self) -> list[tuple[float, str]]:
        """Return the position and text of each tick."""
        return [(self(tick), signed(tick, self.digits)) for tick in self.ticks]

    def plain_labels(self) -> list[tuple[float, str]]:
        """Return the same without a plus sign, for values that are no differences."""
        return [(place, text.removeprefix("+")) for place, text in self.labels()]


def _round_step(rough: float) -> float:
    """Return the next larger step that people like to read: 1, 2 or 5 times a power of ten."""
    if rough <= 0:
        return 1.0
    power = float(10 ** math.floor(math.log10(rough)))
    return next(power * step for step in (1, 2, 5, 10) if power * step >= rough * 0.999)


def signed(value: float, digits: int) -> str:
    """Write a number with its sign, and with a real minus."""
    rounded = round(value, digits)
    if rounded == 0:
        return f"{0:.{digits}f}"
    return f"{rounded:+,.{digits}f}".replace("-", "\N{MINUS SIGN}")
