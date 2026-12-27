"""The report about a panel."""

from collections import Counter
from dataclasses import dataclass
from uuid import UUID

from terrascope.analytics.panel import Band, PanelResult, Station
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN, PRECIPITATION_SUM
from terrascope.reports.page import HEIGHT, WIDTH, draw_coast, project, templates

_CLASSES = {Band.LOW: "low", Band.MIDDLE: "middle", Band.HIGH: "high"}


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
    return templates.get_template("panel.html").render(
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
        coast=draw_coast(),
        width=round(WIDTH),
        height=round(HEIGHT),
    )


def _mark(station: Station) -> _Mark:
    return _Mark(*_place(station), "other", f"{station.name} ({station.location_id}), not chosen")


def _place(station: Station) -> tuple[float, float]:
    return project(station.longitude, station.latitude)


def _kind(reason: str) -> str:
    """Turn ``precipitation_sum: gap of 40 days`` into a reason that can be counted."""
    variable, _, problem = reason.partition(": ")
    if not problem:
        return "moved too far in elevation"
    return f"{variable}: {'gap too long' if problem.startswith('gap') else 'too many days missing'}"
