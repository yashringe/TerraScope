"""The start page, and the page about the data of one place."""

import calendar
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from terrascope.analytics.change import ChangeEstimate
from terrascope.analytics.overview import Overview, PlaceData, SeriesSummary, Trend
from terrascope.domain.lifecycle import RunStatus
from terrascope.domain.variables import VARIABLES, VariableKind
from terrascope.reports.page import (
    HEIGHT,
    WIDTH,
    WORDS,
    Scale,
    Words,
    draw_coast,
    draw_states,
    project,
    signed,
    templates,
)
from terrascope.reports.study import describe_finding

SOURCE_NAMES = {
    "dwd-daily-kl": "DWD station",
    "era5-hourly": "ERA5 weather model",
    "modis-ndvi-16day": "Aqua satellite",
    "viirs-ndvi-16day": "Suomi NPP satellite",
}

STATUS_NAMES = {
    RunStatus.INSUFFICIENT_DATA: "without enough data",
    RunStatus.QUEUED: "queued",
    RunStatus.RUNNING: "running",
    RunStatus.WAITING: "paused until the provider allows more",
    RunStatus.FAILED: "failed",
    RunStatus.CANCELLED: "cancelled",
}


MAX_BAR = 36.0
"""Wider bars would make a few years look heavier than many."""


@dataclass(frozen=True, slots=True)
class _Mark:
    x: float
    y: float
    css_class: str
    label: str
    path: str


def render_overview(overview: Overview) -> str:
    """Return the start page as HTML."""
    marks = []
    for place in sorted(overview.places, key=lambda place: place.in_panel):
        if place.latitude is None or place.longitude is None:
            continue
        sources = ", ".join(_name_source(source.dataset_id) for source in place.sources)
        marks.append(
            _Mark(
                *project(place.longitude, place.latitude),
                "blue" if place.in_panel or not overview.progress else "other",
                f"{place.name} ({place.location_id}): {sources}",
                f"/data/{place.sources[0].version_id}",
            )
        )
    study = overview.study
    return templates.get_template("overview.html").render(
        overview=overview,
        name_source=_name_source,
        marks=marks,
        study=study,
        findings=[describe_finding(finding, study) for finding in study.result.findings]
        if study
        else [],
        period=f"{study.inputs.start.year} to {study.inputs.end.year - 1}" if study else "",
        trends=_group_trends(overview.trends),
        work=_tell_statuses(overview.unfinished),
        progress=[(item, _tell_statuses(item.others)) for item in overview.progress],
        coast=draw_coast(),
        borders=draw_states(),
        width=round(WIDTH),
        height=round(HEIGHT),
    )


def render_place(data: PlaceData) -> str:
    """Return the page about one dataset version as HTML."""
    return templates.get_template("place.html").render(
        data=data,
        place=data.place,
        source=data.source,
        name_source=_name_source,
        others=[s for s in data.place.sources if s.version_id != data.source.version_id],
        series=[_describe_series(item) for item in data.series],
        quality=data.quality.variables,
        spans=[
            _tell_hours(hours)
            for hours in sorted({v.interval_hours for v in data.quality.variables})
        ],
        quality_names={name: _name_variable(name) for name in VARIABLES},
        trends=_group_trends(data.trends),
    )


def _name_source(dataset_id: str) -> str:
    return SOURCE_NAMES.get(dataset_id, dataset_id)


def _name_variable(name: str) -> str:
    return WORDS[name].title if name in WORDS else name.replace("_", " ").capitalize()


def _tell_hours(hours: float) -> str:
    if hours > 24:
        return f"{hours / 24:g} days"
    return "one hour" if hours == 1 else f"{hours:g} hours"


def _tell_statuses(counts: Mapping[str, int]) -> str:
    return ", ".join(
        f"{count} {name}" for status, name in STATUS_NAMES.items() if (count := counts.get(status))
    )


def _group_trends(trends: Sequence[Trend]) -> list[dict[str, object]]:
    """Draw the intervals of one variable on one scale, so that they can be compared."""
    groups: dict[str, list[Trend]] = {}
    for trend in trends:
        groups.setdefault(trend.inputs.variable, []).append(trend)
    result = []
    for name, words in WORDS.items():
        if not (items := groups.get(name)):
            continue
        values = [
            value
            for item in items
            for value in (item.result.change_low, item.result.change_high)
            if value is not None
        ]
        scale = Scale(values, 6, 234)
        result.append(
            {
                "words": words,
                "zero": scale(0),
                "rows": [
                    {
                        "trend": item,
                        "period": f"{item.inputs.start:%b %Y} to {_last_month(item)}",
                        "text": _tell_trend(item.result, words),
                        "interval": _place_interval(item.result, scale),
                        "is_clear": item.result.distinguishable_from_zero,
                    }
                    for item in items
                ],
            }
        )
    return result


def _last_month(trend: Trend) -> str:
    end = trend.inputs.end
    year, month = (end.year, end.month - 1) if end.month > 1 else (end.year - 1, 12)
    return f"{calendar.month_abbr[month]} {year}"


def _tell_trend(result: ChangeEstimate, words: Words) -> str:
    if result.change is None or result.change_low is None or result.change_high is None:
        return f"No estimate: {result.reason}"
    low, high = signed(result.change_low, words.digits), signed(result.change_high, words.digits)
    return f"{signed(result.change, words.digits)} {words.unit} ({low} to {high})"


def _place_interval(result: ChangeEstimate, scale: Scale) -> tuple[float, float, float] | None:
    if result.change is None or result.change_low is None or result.change_high is None:
        return None
    return scale(result.change_low), scale(result.change), scale(result.change_high)


def _describe_series(series: SeriesSummary) -> dict[str, object]:
    words = WORDS[series.variable]
    variable = VARIABLES[series.variable]
    is_amount = variable.kind is VariableKind.ACCUMULATION
    unit = "mm" if is_amount else words.unit
    digits = max(words.digits - 1, 0)

    def write(value: float) -> str:
        return f"{value:,.{digits}f} {unit}".strip()

    years = [(year, value, f"{year}: {write(value)}") for year, value in series.years]
    months = [
        (month, value, f"{calendar.month_name[month]}: {write(value)}")
        for month, value in series.calendar
    ]
    first, last = variable.season[0], variable.season[-1]
    return {
        "series": series,
        "words": words,
        "unit": unit,
        "yearly": "Sum of each year" if is_amount else "Average of each year",
        "season": None
        if len(variable.season) == 12
        else f"{calendar.month_name[first]} to {calendar.month_name[last]}",
        "years": _draw(years, bars=is_amount, names=_name_years(series.years)),
        "calendar": _draw(
            months, bars=is_amount, names={n: calendar.month_abbr[n][0] for n in range(1, 13)}
        ),
        "table": [(year, write(value)) for year, value in series.years],
    }


def _name_years(years: Sequence[tuple[int, float]]) -> dict[int, str]:
    """Write every year if there are few, and otherwise only the round ones."""
    if not years:
        return {}
    first, last = years[0][0], years[-1][0]
    step = 1 if last - first < 12 else 5
    return {year: str(year) for year in range(first, last + 1) if year % step == 0}


def _draw(
    points: Sequence[tuple[int, float, str]], *, bars: bool, names: Mapping[int, str]
) -> dict[str, object] | None:
    """Draw amounts as bars from zero, and everything else as a line that breaks at gaps."""
    if len(points) < 2:
        return None
    width, height, left, right, bottom = 560, 240, 56, 544, 212
    scale = Scale([value for _, value, _ in points], bottom, 12, zero=bars)
    first = points[0][0]
    step = (right - left) / (points[-1][0] - first + 1)
    bar = min(step - 2, MAX_BAR)

    def middle(position: int) -> float:
        return left + (position - first + 0.5) * step

    pieces: list[list[str]] = []
    before = None
    for position, value, _ in points:
        if before is None or position != before + 1:
            pieces.append([])
        pieces[-1].append(f"{middle(position):.1f},{scale(value):.1f}")
        before = position
    return {
        "width": width,
        "height": height,
        "left": left,
        "ticks": scale.plain_labels(),
        "bars": [
            {
                "x": middle(position) - bar / 2,
                "y": scale(value),
                "width": bar,
                "height": max(scale(0) - scale(value), 0.5),
            }
            for position, value, _ in points
        ]
        if bars
        else [],
        "lines": [] if bars else [" ".join(piece) for piece in pieces],
        "dots": [] if bars else [(middle(position), scale(value)) for position, value, _ in points],
        "names": [
            (middle(position), text)
            for position, text in names.items()
            if first <= position <= points[-1][0]
        ],
        "hits": [
            {"x": middle(position) - step / 2, "width": step, "label": label}
            for position, _, label in points
        ],
    }
