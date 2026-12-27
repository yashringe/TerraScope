"""The report about a panel."""

import math
from collections import Counter
from dataclasses import dataclass
from uuid import UUID

from jinja2 import Environment, PackageLoader, StrictUndefined

from terrascope.analytics.panel import Band, PanelResult, Station
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN, PRECIPITATION_SUM
from terrascope.reference import coastline

_WEST, _EAST, _SOUTH, _NORTH = 5.4, 15.6, 47.0, 55.3
_HEIGHT = 640.0
_PER_DEGREE = _HEIGHT / (_NORTH - _SOUTH)
_STRETCH = math.cos(math.radians((_SOUTH + _NORTH) / 2))
_WIDTH = (_EAST - _WEST) * _PER_DEGREE * _STRETCH

_CLASSES = {Band.LOW: "low", Band.MIDDLE: "middle", Band.HIGH: "high"}

# Station names come from a download. Escaping keeps them from being read as HTML.
_templates = Environment(
    loader=PackageLoader("terrascope.reports"), autoescape=True, undefined=StrictUndefined
)


@dataclass(frozen=True, slots=True)
class _Mark:
    x: float
    y: float
    css_class: str
    label: str


def render_panel(panel_id: UUID, panel: PanelResult) -> str:
    """Return the report as an HTML page."""
    chosen = {member.location_id for member in panel.members}
    others = [station for station in panel.stations if station.location_id not in chosen]
    rejected = [station for station in others if station.rejected_because]
    groups: dict[str, list[dict[str, object]]] = {}
    for group in panel.groups:
        groups.setdefault(group.property, []).append(
            {
                **group.model_dump(),
                "panel_share": group.panel / len(panel.members) if panel.members else 0.0,
                "active_share": group.active / len(panel.stations),
            }
        )
    return _templates.get_template("panel.html").render(
        panel_id=panel_id,
        panel=panel,
        variables=(AIR_TEMPERATURE_MEAN.name, PRECIPITATION_SUM.name),
        chosen=[
            (member, _Mark(*_place(member), _CLASSES[member.band], "")) for member in panel.members
        ],
        others=[_mark(station) for station in others],
        rejected=rejected,
        reasons=Counter(_kind(reason) for s in rejected for reason in s.rejected_because),
        groups=groups,
        bands=[(css_class, str(band)) for band, css_class in _CLASSES.items()],
        coast=[
            " ".join("{:.1f},{:.1f}".format(*_project(x, y)) for x, y in line)
            for line in coastline()
        ],
        width=round(_WIDTH),
        height=round(_HEIGHT),
    )


def _mark(station: Station) -> _Mark:
    return _Mark(*_place(station), "other", f"{station.name} ({station.location_id}), not chosen")


def _place(station: Station) -> tuple[float, float]:
    return _project(station.longitude, station.latitude)


def _project(longitude: float, latitude: float) -> tuple[float, float]:
    """Return the position on the map. One kilometre is equally long in both directions."""
    return (longitude - _WEST) * _PER_DEGREE * _STRETCH, (_NORTH - latitude) * _PER_DEGREE


def _kind(reason: str) -> str:
    """Turn ``precipitation_sum: gap of 40 days`` into a reason that can be counted."""
    variable, _, problem = reason.partition(": ")
    if not problem:
        return "moved too far in elevation"
    return f"{variable}: {'gap too long' if problem.startswith('gap') else 'too many days missing'}"
