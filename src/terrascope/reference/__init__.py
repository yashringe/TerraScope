"""Small map extracts from Natural Earth (public domain), made by ``make_reference_maps.py``."""

import json
from functools import cache
from importlib.resources import files

Line = list[tuple[float, float]]
"""Longitude and latitude of each corner."""


@cache
def coastline() -> list[Line]:
    """Return the coast near Germany at a scale of 1:10 million."""
    return _load("coast.json")


@cache
def urban_areas() -> list[Line]:
    """Return the outlines of built-up areas, which were mapped by satellite around 2002."""
    return _load("urban.json")


def _load(name: str) -> list[Line]:
    lines: list[Line] = json.loads(files(__name__).joinpath(name).read_text("utf-8"))
    return lines
