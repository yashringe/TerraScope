"""Cut the coast, urban areas and German states out of Natural Earth.

Usage: make_reference_maps.py. It downloads about 80 MB and writes three small JSON files.
"""

import json
from itertools import groupby, pairwise
from pathlib import Path
from typing import Any

import httpx

COMMIT = "ca96624a56bd078437bca8184e78163e5039ad19"
SOURCE = f"https://raw.githubusercontent.com/nvkelso/natural-earth-vector/{COMMIT}/geojson"
WEST, SOUTH, EAST, NORTH = 5.5, 47.0, 15.5, 55.5
TARGET = Path(__file__).parents[1] / "src" / "terrascope" / "reference"


def download(name: str) -> list[dict[str, Any]]:
    """Download one map layer."""
    response = httpx.get(f"{SOURCE}/{name}.geojson", timeout=120)
    response.raise_for_status()
    features: list[dict[str, Any]] = response.json()["features"]
    return features


def load(name: str) -> list[dict[str, Any]]:
    """Download the shapes of one map layer."""
    return [feature["geometry"] for feature in download(name)]


def lines(geometry: dict[str, Any]) -> list[Any]:
    """Return the lines or rings of any geometry."""
    parts = geometry["coordinates"]
    if geometry["type"] == "LineString":
        return [parts]
    if geometry["type"] == "MultiPolygon":
        return [ring for polygon in parts for ring in polygon]
    return list(parts)


def is_near(line: list[list[float]]) -> bool:
    """Whether any part of the line is in the map section."""
    return any(WEST <= x <= EAST and SOUTH <= y <= NORTH for x, y in line)


def write(name: str, layer: str) -> None:
    """Write all nearby lines with coordinates rounded to about 100 m."""
    kept = [
        [list(corner) for corner, _ in groupby((round(x, 3), round(y, 3)) for x, y in line)]
        for geometry in load(layer)
        for line in lines(geometry)
        if is_near(line)
    ]
    if layer == "ne_10m_coastline":  # Some coastlines continue far beyond the section.
        kept = [part for line in kept for part in clip(line)]
    TARGET.mkdir(exist_ok=True)
    text = json.dumps(kept, separators=(",", ":"))
    (TARGET / name).write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"{name}: {len(kept)} lines, {len(text) // 1000} kB")


def write_states() -> None:
    """Write the outline of each German state as polygons with their holes."""
    states = {}
    for feature in download("ne_10m_admin_1_states_provinces"):
        about, shape = feature["properties"], feature["geometry"]
        if about["iso_a2"] != "DE":
            continue
        polygons = shape["coordinates"]
        if shape["type"] == "Polygon":
            polygons = [polygons]
        states[about["iso_3166_2"]] = {
            "name": about["name"],
            "polygons": [
                [[[round(x, 4), round(y, 4)] for x, y in ring] for ring in polygon]
                for polygon in polygons
            ],
        }
    text = json.dumps(dict(sorted(states.items())), separators=(",", ":"), ensure_ascii=False)
    (TARGET / "states.json").write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"states.json: {len(states)} states, {len(text) // 1000} kB")


def clip(line: list[list[float]]) -> list[list[list[float]]]:
    """Keep the stretches with at least one end of each segment in the section."""
    parts: list[list[list[float]]] = [[]]
    for start, end in pairwise(line):
        if is_near([start, end]):
            parts[-1] = parts[-1] or [start]
            parts[-1].append(end)
        elif parts[-1]:
            parts.append([])
    return [part for part in parts if part]


if __name__ == "__main__":
    write("coast.json", "ne_10m_coastline")
    write("urban.json", "ne_10m_urban_areas")
    write_states()
