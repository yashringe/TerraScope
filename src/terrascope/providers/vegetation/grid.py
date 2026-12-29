"""The pixel grid of NASA's land products, and how much of each pixel lies in a region.

The grid uses the sinusoidal projection on a sphere. All its pixels have the same area, so the
area of a region is the sum of the shares of its pixels.
"""

import math
from dataclasses import dataclass, replace

import numpy as np
import shapely

from terrascope.domain.geography import Point, Region

RADIUS_M = 6_371_007.181
TILE_M = math.pi * RADIUS_M / 18
"""Side of a tile. There are 36 from west to east and 18 from north to south."""

_ROUNDING = 1e-9
"""A smaller share of a pixel only comes from rounding."""

_WEST = -math.pi * RADIUS_M
_NORTH = math.pi * RADIUS_M / 2

_SQUARES_AT_ONCE = 50_000


@dataclass(frozen=True, slots=True)
class Window:
    """A rectangle of pixels. Rows count from the North Pole and columns from 180° west."""

    row: int
    column: int
    rows: int
    columns: int
    side_m: float
    """Side of a pixel."""

    def centre(self) -> Point:
        """Return the position of the middle pixel."""
        x = _WEST + (self.column + self.columns // 2 + 0.5) * self.side_m
        latitude = (_NORTH - (self.row + self.rows // 2 + 0.5) * self.side_m) / RADIUS_M
        return Point(math.degrees(latitude), math.degrees(x / RADIUS_M / math.cos(latitude)))

    def within(self, outer: "Window") -> tuple[slice, slice]:
        """Return where this window lies in a larger one."""
        row, column = self.row - outer.row, self.column - outer.column
        return slice(row, row + self.rows), slice(column, column + self.columns)

    def overlap(self, other: "Window") -> "Window | None":
        """Return the pixels that both have."""
        row, column = max(self.row, other.row), max(self.column, other.column)
        rows = min(self.row + self.rows, other.row + other.rows) - row
        columns = min(self.column + self.columns, other.column + other.columns) - column
        if rows <= 0 or columns <= 0:
            return None
        return replace(self, row=row, column=column, rows=rows, columns=columns)

    def split(self, longest: int) -> list["Window"]:
        """Cut into parts whose sides have at most this many pixels."""
        parts = []
        down, across = math.ceil(self.rows / longest), math.ceil(self.columns / longest)
        for i in range(down):
            top, bottom = self.rows * i // down, self.rows * (i + 1) // down
            for j in range(across):
                left, right = self.columns * j // across, self.columns * (j + 1) // across
                parts.append(
                    replace(
                        self,
                        row=self.row + top,
                        column=self.column + left,
                        rows=bottom - top,
                        columns=right - left,
                    )
                )
        return parts


@dataclass(frozen=True, slots=True)
class Mask:
    """The share of each pixel that lies in a region."""

    window: Window
    shares: np.ndarray

    @property
    def area_km2(self) -> float:
        """Area of the region on the grid."""
        return float(self.shares.sum()) * self.window.side_m**2 / 1e6


def cover(region: Region, pixels_per_tile: int) -> Mask:
    """Calculate the exact share of every pixel, also where the border cuts through it."""
    shape = shapely.union_all(
        [
            shapely.Polygon(_project(outline), [_project(hole) for hole in holes])
            for outline, *holes in region.polygons
        ]
    )
    side = TILE_M / pixels_per_tile
    west, south, east, north = shape.bounds
    row, column = math.floor((_NORTH - north) / side), math.floor((west - _WEST) / side)
    window = Window(
        row,
        column,
        math.ceil((_NORTH - south) / side) - row,
        math.ceil((east - _WEST) / side) - column,
        side,
    )
    shapely.prepare(shape)
    shares = np.zeros((window.rows, window.columns))
    # A few rows at a time, because the squares of a large state would fill the memory.
    step = max(1, _SQUARES_AT_ONCE // window.columns)
    left = _WEST + (column + np.arange(window.columns)) * side
    for start in range(0, window.rows, step):
        part = shares[start : start + step]
        top = _NORTH - (row + start + np.arange(len(part))) * side
        x, y = np.meshgrid(left, top)
        pixels = shapely.box(x, y - side, x + side, y)
        part[shapely.contains(shape, pixels)] = 1
        cut = (part == 0) & shapely.intersects(shape, pixels)
        part[cut] = shapely.area(shapely.intersection(shape, pixels[cut])) / side**2
    shares[shares < _ROUNDING] = 0
    return Mask(window, shares)


def locate(west_m: float, south_m: float, rows: int, columns: int, side_m: float) -> Window:
    """Return the pixels of a rectangle, given its lower left corner in metres.

    Raises:
        ValueError: If the corner is not a corner of the grid.
    """
    column = (west_m - _WEST) / side_m
    bottom = (_NORTH - south_m) / side_m
    if abs(column - round(column)) > 0.05 or abs(bottom - round(bottom)) > 0.05:
        raise ValueError("the pixels do not fit the grid of the product")
    return Window(round(bottom) - rows, round(column), rows, columns, side_m)


def _project(ring: tuple[tuple[float, float], ...]) -> np.ndarray:
    """Convert longitude and latitude to metres."""
    longitude, latitude = np.radians(np.asarray(ring, dtype="float64")).T
    return np.column_stack([RADIUS_M * longitude * np.cos(latitude), RADIUS_M * latitude])
