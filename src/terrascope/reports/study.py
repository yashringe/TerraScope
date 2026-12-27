"""The report about a regional change."""

import calendar
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from terrascope.analytics.anomalies import THRESHOLD, Label
from terrascope.analytics.change import ChangeEstimate
from terrascope.analytics.sensitivity import Choice, Comparison, Verdict
from terrascope.analytics.series import PeriodClass, ValidationType
from terrascope.analytics.study import Finding, Study
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN, PRECIPITATION_SUM
from terrascope.reports.page import HEIGHT, WIDTH, draw_coast, project, templates

METHOD_CHANGE = date(2001, 4, 1)
"""When most DWD stations changed how they determine the daily mean temperature."""

MANY = 20
"""From this number on, variants are drawn as a range instead of as single dots."""


@dataclass(frozen=True, slots=True)
class _Words:
    """How a report names a variable and its values."""

    title: str
    change: str
    unit: str
    month_unit: str
    digits: int
    rise: str
    fall: str
    """Colours of a rise and a fall. Red means warmer, and blue means wetter."""


_WORDS = {
    AIR_TEMPERATURE_MEAN.name: _Words(
        "Temperature", "Observed temperature change", "°C", "°C", 2, "red", "blue"
    ),
    PRECIPITATION_SUM.name: _Words(
        "Precipitation",
        "Observed precipitation change",
        "mm per year",
        "mm per month",
        0,
        "blue",
        "red",
    ),
}

_VERDICTS = {
    Verdict.ROBUST: "The direction is robust: it stays the same with every choice that was tested.",
    Verdict.SENSITIVE: "The direction is sensitive: it depends on ",
    Verdict.INCOMPLETE: "No tested choice changes the direction, but the test is incomplete:"
    " it lacks ",
}

_CHOICES = {
    Choice.STATIONS: "which station you look at",
    Choice.STATES: "which states are included",
    Choice.PANELS: "which suitable stations are chosen",
    Choice.RELAXED: "how complete the records must be",
    Choice.REFERENCE: "the reference period",
    Choice.BOUNDARIES: "the first and last year",
    Choice.SOURCE: "the data source",
}

LABELS = {
    Label.EVENT: "plausible event",
    Label.DATA_ERROR: "suspected data error",
    Label.UNDETERMINED: "undetermined",
}

VALIDATION = {
    ValidationType.INTERNAL_CONSISTENCY: "The stations are compared with ERA5 below. Both share"
    " inputs, so agreement does not show that either is right.",
    ValidationType.REFERENCE_COMPARISON: "The automatic tests compare the slope, the correlation"
    " and the ranks with SciPy, and the memory of a series with statsmodels.",
    ValidationType.SYNTHETIC_GROUND_TRUTH: "The automatic tests check that the methods find changes"
    ", unusual months and fragile results that were planted in artificial data.",
    ValidationType.INDEPENDENT_VALIDATION: "None. There is no comparison with measurements that"
    " share nothing with these sources.",
}


class _Scale:
    """Turns values into positions."""

    def __init__(self, values: Sequence[float], start: float, end: float) -> None:
        low, high = min(0.0, *values), max(0.0, *values)
        step = _round_step((high - low) / 5)
        self._low = math.floor(low / step) * step
        self._high = math.ceil(high / step) * step
        self._start, self._end = start, end
        count = round((self._high - self._low) / step)
        self.digits = max(0, -math.floor(math.log10(step) + 1e-9))
        self.ticks = [self._low + number * step for number in range(count + 1)]

    def __call__(self, value: float) -> float:
        share = (value - self._low) / (self._high - self._low)
        return self._start + share * (self._end - self._start)

    def labels(self) -> list[tuple[float, str]]:
        """Return the position and text of each tick."""
        return [(self(tick), _signed(tick, self.digits)) for tick in self.ticks]


def render_study(study: Study) -> str:
    """Return the report as an HTML page."""
    inputs = study.inputs
    findings = [_describe(finding, study) for finding in study.result.findings]
    return templates.get_template("study.html").render(
        study=study,
        inputs=inputs,
        period=f"{inputs.start.year} to {inputs.end.year - 1}",
        reference=f"{inputs.reference_start.year} to {inputs.reference_end.year - 1}",
        years=inputs.end.year - inputs.start.year,
        findings=findings,
        validation=[(str(kind).replace("_", " "), text) for kind, text in VALIDATION.items()],
        is_short=any(
            finding.change.period_class is PeriodClass.SHORT for finding in study.result.findings
        ),
        mixes_methods=AIR_TEMPERATURE_MEAN.name in inputs.variables
        and inputs.reference_start < METHOD_CHANGE < inputs.reference_end,
        warnings=[*study.result.warnings, *study.panel.warnings],
        threshold=THRESHOLD,
        coast=draw_coast(),
        map_width=round(WIDTH),
        map_height=round(HEIGHT),
    )


def _describe(finding: Finding, study: Study) -> dict[str, object]:
    words = _WORDS[finding.variable]
    comparisons = finding.sensitivity.comparisons if finding.sensitivity else []
    return {
        "finding": finding,
        "words": words,
        "number": lambda value: "" if value is None else _signed(value, words.digits),
        "plain": lambda value: "" if value is None else f"{value:,.{max(words.digits - 1, 0)}f}",
        "headline": _tell_change(finding.change, words, study),
        "verdict": _tell_verdict(finding),
        "years": _draw_years(finding, study),
        "calendar": _draw_calendar(finding, words),
        "map": _draw_map(finding, words),
        "experiment": _draw_experiment(finding, comparisons),
        "labels": LABELS,
        "agreement": finding.agreement,
    }


def _tell_change(change: ChangeEstimate, words: _Words, study: Study) -> str:
    first, last = study.inputs.start.year, study.inputs.end.year - 1
    if change.change is None or change.change_low is None or change.change_high is None:
        return f"There is no estimate, because {change.reason}."
    verb = "rose" if change.change > 0 else "fell"
    size = f"{abs(change.change):,.{words.digits}f} {words.unit}"
    low, high = _signed(change.change_low, words.digits), _signed(change.change_high, words.digits)
    text = (
        f"{words.title} {verb} by {size} from {first} to {last}. The {change.confidence:.0%}"
        f" interval reaches from {low} to {high} {words.unit}."
    )
    if change.distinguishable_from_zero:
        return f"{text} It does not include zero."
    return f"{text} It includes zero, so these years alone do not show a clear change."


def _tell_verdict(finding: Finding) -> str:
    sensitivity = finding.sensitivity
    if sensitivity is None:
        return ""
    text = _VERDICTS[sensitivity.verdict]
    if sensitivity.verdict is Verdict.SENSITIVE:
        return text + _join([_CHOICES[choice] for choice in sensitivity.changed_by]) + "."
    if sensitivity.verdict is Verdict.INCOMPLETE:
        return (
            text + _join([f"the comparison “{choice}”" for choice in sensitivity.not_tested]) + "."
        )
    return text


def _draw_years(finding: Finding, study: Study) -> dict[str, object] | None:
    """Draw one column for each year, and the line over the analysed ones."""
    if not finding.years:
        return None
    width, height, left, bottom = 720, 240, 56, 212
    scale = _Scale([item.anomaly for item in finding.years], bottom, 12)
    first, last = finding.years[0].year, finding.years[-1].year
    step = (width - left - 16) / (last - first + 1)
    columns = []
    for item in finding.years:
        top, foot = sorted((scale(item.anomaly), scale(0)))
        columns.append(
            {
                "x": left + (item.year - first) * step + 1,
                "y": top,
                "width": step - 2,
                "height": max(foot - top, 0.5),
                "inside": study.inputs.start.year <= item.year < study.inputs.end.year,
                "item": item,
            }
        )
    return {
        "width": width,
        "height": height,
        "left": left,
        "columns": columns,
        "ticks": scale.labels(),
        "zero": scale(0),
        "years": [
            (left + (year - first + 0.5) * step, year)
            for year in range(first, last + 1)
            if year % 5 == 0
        ],
    }


def _draw_calendar(finding: Finding, words: _Words) -> dict[str, object] | None:
    """Draw the usual course of the year in both periods."""
    rows = [
        (item.month, item.reference, item.period)
        for item in finding.calendar
        if item.reference is not None and item.period is not None
    ]
    if len(rows) < 12:
        return None
    width, height, left, bottom = 480, 240, 44, 212
    scale = _Scale([value for row in rows for value in row[1:]], bottom, 12)
    step = (width - left) / 12

    def place(month: int, value: float) -> tuple[float, float]:
        return left + (month - 0.5) * step, scale(value)

    lines = {
        name: [place(row[0], row[column]) for row in rows]
        for name, column in (("reference", 1), ("period", 2))
    }
    return {
        "width": width,
        "height": height,
        "left": left,
        "ticks": [(scale(tick), f"{tick:.{scale.digits}f}") for tick in scale.ticks],
        "lines": {
            name: " ".join(f"{x:.1f},{y:.1f}" for x, y in points) for name, points in lines.items()
        },
        "months": [
            {
                "x": left + (month - 1) * step,
                "middle": left + (month - 0.5) * step,
                "width": step,
                "initial": calendar.month_abbr[month][0],
                "label": f"{calendar.month_name[month]}: {reference:.1f} {words.month_unit}"
                f" in the reference period, {period:.1f} in the analysed one",
            }
            for month, reference, period in rows
        ],
    }


def _draw_map(finding: Finding, words: _Words) -> dict[str, object]:
    """Draw a triangle for each station. Its area shows the size of the change."""
    known = [(s, s.per_decade) for s in finding.stations if s.per_decade is not None]
    largest = max((abs(value) for _, value in known), default=1.0) or 1.0
    marks = []
    for station, value in sorted(known, key=lambda pair: -abs(pair[1])):
        x, y = project(station.longitude, station.latitude)
        marks.append(
            {
                "points": _triangle(x, y, 13 * math.sqrt(abs(value) / largest), up=value > 0),
                "color": words.rise if value > 0 else words.fall,
                "label": f"{station.name} ({station.location_id}):"
                f" {_signed(value, words.digits)} {words.unit} per decade",
            }
        )
    rising = sum(value > 0 for _, value in known)
    return {
        "marks": marks,
        "rising": rising,
        "falling": len(known) - rising,
        "rise": {"points": _triangle(9, 9, 7, up=True), "color": words.rise},
        "fall": {"points": _triangle(9, 9, 7, up=False), "color": words.fall},
        "largest": f"{largest:,.{words.digits}f} {words.unit} per decade",
    }


def _triangle(x: float, y: float, size: float, *, up: bool) -> str:
    size = max(size, 2.5)
    tip, base = (y - size, y + size * 0.7) if up else (y + size, y - size * 0.7)
    corners = [(x, tip), (x - size, base), (x + size, base)]
    return " ".join(f"{a:.1f},{b:.1f}" for a, b in corners)


def _draw_experiment(
    finding: Finding, comparisons: Sequence[Comparison]
) -> dict[str, object] | None:
    """Draw the slopes of all variants, one row for each choice."""
    main = finding.change.per_decade
    if main is None:
        return None
    values = [v.per_decade for c in comparisons for v in c.variants if v.per_decade is not None]
    width, left, row_height, top = 720, 170, 34, 8
    scale = _Scale([main, *values], left, width - 16)
    rows = []
    for number, item in enumerate(comparisons):
        slopes = [(v.label, v.per_decade) for v in item.variants if v.per_decade is not None]
        rows.append(
            {
                "item": item,
                "y": top + (number + 0.5) * row_height,
                "range": None
                if item.lowest is None or item.highest is None
                else (scale(item.lowest), scale(item.highest)),
                "median": None if item.median is None else scale(item.median),
                "dots": [(scale(value), label, value) for label, value in slopes]
                if len(slopes) < MANY
                else [],
            }
        )
    bottom = top + len(comparisons) * row_height
    return {
        "width": width,
        "height": bottom + 28,
        "bottom": bottom,
        "top": top,
        "rows": rows,
        "main": scale(main),
        "zero": scale(0),
        "ticks": scale.labels(),
    }


def _round_step(rough: float) -> float:
    """Return the next larger step that people like to read: 1, 2 or 5 times a power of ten."""
    if rough <= 0:
        return 1.0
    power = float(10 ** math.floor(math.log10(rough)))
    return next(power * step for step in (1, 2, 5, 10) if power * step >= rough * 0.999)


def _signed(value: float, digits: int) -> str:
    """Write a number with its sign, and with a real minus."""
    rounded = round(value, digits)
    if rounded == 0:
        return f"{0:.{digits}f}"
    return f"{rounded:+,.{digits}f}".replace("-", "\N{MINUS SIGN}")


def _join(items: Sequence[str]) -> str:
    if len(items) < 2:
        return "".join(items)
    return f"{', '.join(items[:-1])} and {items[-1]}"
