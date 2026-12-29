"""Small map extracts from Natural Earth (public domain), made by ``make_reference_maps.py``."""

import json
from functools import cache
from importlib.resources import files
from typing import Any

from terrascope.domain.geography import Region

Line = list[tuple[float, float]]
"""Longitude and latitude of each corner."""


@cache
def coastline() -> list[Line]:
    """Return the coast near Germany at a scale of 1:10 million."""
    lines: list[Line] = _load("coast.json")
    return lines


@cache
def urban_areas() -> list[Line]:
    """Return the outlines of built-up areas, which were mapped by satellite around 2002."""
    lines: list[Line] = _load("urban.json")
    return lines


@cache
def states() -> dict[str, Region]:
    """Return the German states at a scale of 1:10 million, by their ISO 3166-2 code."""
    return {
        code: Region(
            region_id=code,
            name=state["name"],
            polygons=tuple(
                tuple(tuple((x, y) for x, y in ring) for ring in polygon)
                for polygon in state["polygons"]
            ),
            source="Natural Earth, 1:10 million",
        )
        for code, state in _load("states.json").items()
    }


def _load(name: str) -> Any:
    return json.loads(files(__name__).joinpath(name).read_text("utf-8"))
