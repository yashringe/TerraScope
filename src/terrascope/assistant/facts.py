"""Results as sentences. Every number in an answer is written here or taken from here."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from terrascope.analytics.change import ChangeEstimate, TrendResult
from terrascope.analytics.compare import CompareResult
from terrascope.analytics.correlation import CorrelationResult
from terrascope.analytics.describe import SeasonalResult, StatisticsResult
from terrascope.analytics.operations import OPERATIONS
from terrascope.analytics.sensitivity import Sensitivity, Verdict
from terrascope.analytics.series import PeriodClass
from terrascope.analytics.study import AnomalyResult, StudyResult
from terrascope.assistant.periods import describe_period
from terrascope.assistant.planning import PLAIN_NAMES
from terrascope.assistant.state import Step
from terrascope.domain.periods import DatePeriod

MAX_EXAMPLES = 5
_UNITS = {"degC": "°C", "1": ""}


@dataclass(frozen=True, slots=True)
class Fact:
    """One statement with its number.

    ``direction`` is 1 for a rise, -1 for a fall and None if the number is no change.
    ``uncertain`` means that the interval includes zero, which a summary may not hide.
    """

    meaning: str
    text: str
    direction: int | None = None
    uncertain: bool = False


@dataclass(slots=True)
class Findings:
    """What an answer can say."""

    facts: dict[str, Fact] = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)

    def add(self, other: "Findings", prefix: str) -> None:
        """Append the findings of another step."""
        self.facts |= {f"{prefix}{key}": fact for key, fact in other.facts.items()}
        self.lines += other.lines
        for text in other.limitations:
            if text not in self.limitations:
                self.limitations.append(text)


def describe_result(step: Step, document: Mapping[str, Any]) -> Findings:
    """Turn the stored result of a step into sentences.

    Raises:
        ValidationError: If the document is not a result of the operation.
    """
    result: Any = OPERATIONS[step.operation].result.model_validate(document)
    findings = Findings()
    if result.reason is not None and not isinstance(result, StudyResult):
        findings.lines.append(f"{step.title}: there is no result, because {result.reason}.")
    else:
        _WRITERS[step.operation](step, result, findings)
    for warning in result.warnings:
        findings.limitations.append(warning)
    return findings


def number(value: float, unit: str = "", *, signed: bool = False, digits: int | None = None) -> str:
    """Write a number with its unit, and a real minus sign."""
    if unit == "1":
        digits = 3
    if digits is None:
        digits = 0 if unit.startswith("mm") and abs(value) >= 10 else 2
    text = f"{value:+.{digits}f}" if signed else f"{value:.{digits}f}"
    if float(text) == 0:
        text = text.lstrip("+-")
    return f"{text.replace('-', '−')} {_plain(unit)}".strip()  # noqa: RUF001


def _plain(unit: str) -> str:
    return _UNITS.get(unit, unit)


def _write_change(change: ChangeEstimate, title: str, key: str, findings: Findings) -> None:
    if change.change is None or change.change_low is None or change.change_high is None:
        findings.lines.append(f"{title}: there is no estimate, because {change.reason}.")
        return
    unit = change.unit
    direction = 1 if change.change > 0 else -1
    uncertain = not change.distinguishable_from_zero
    value = number(change.change, unit, signed=True)
    interval = (
        f"{number(change.change_low, unit, signed=True)} to"
        f" {number(change.change_high, unit, signed=True)}"
    )
    findings.facts[f"{key}change"] = Fact(
        f"{title}: change over the whole period", value, direction, uncertain
    )
    findings.facts[f"{key}interval"] = Fact(
        f"{title}: {change.confidence:.0%} interval of the change", interval
    )
    line = f"{title}: {value} ({change.confidence:.0%} interval {interval})."
    if change.per_decade is not None:
        decade = f"{number(change.per_decade, unit, signed=True)} per decade"
        findings.facts[f"{key}per_decade"] = Fact(
            f"{title}: the same per decade", decade, direction, uncertain
        )
        line += f" That is {decade}."
    if change.distinguishable_from_zero:
        line += " The interval does not include zero."
        findings.facts[f"{key}clarity"] = Fact(
            f"{title}: how clear the change is", "the interval does not include zero"
        )
    else:
        line += " The interval includes zero, so the data do not show clearly that it changed."
        findings.facts[f"{key}clarity"] = Fact(
            f"{title}: how clear the change is", "the interval includes zero"
        )
    findings.lines.append(line)
    if change.period_class is PeriodClass.SHORT:
        years = change.months_expected / change.months_per_year
        findings.limitations.append(
            f"This is an observed change over {years:g} years. It says nothing about the climate,"
            " which needs at least 30 years, or about causes."
        )
    else:
        findings.limitations.append("This is an observed change. It says nothing about causes.")


def _write_trend(step: Step, result: TrendResult, findings: Findings) -> None:
    _write_change(result, step.title, "", findings)


def _write_study(step: Step, result: StudyResult, findings: Findings) -> None:
    period = describe_period(_period(step))
    for finding in result.findings:
        name = PLAIN_NAMES[finding.variable]
        title = f"{name.capitalize()} in Germany, {period}"
        _write_change(finding.change, title, f"{name}_", findings)
        if finding.sensitivity is None:
            continue
        rising = sum((item.per_decade or 0) > 0 for item in finding.stations)
        counted = sum(item.per_decade is not None for item in finding.stations)
        stations = f"{rising} of {counted} stations"
        findings.facts[f"{name}_stations_rising"] = Fact(
            f"{title}: at how many stations the value rose", stations
        )
        verdict = _describe_verdict(finding.sensitivity)
        findings.facts[f"{name}_verdict"] = Fact(
            f"{title}: whether the direction depends on the choices made", verdict
        )
        findings.lines.append(
            f"{title}: the value rose at {stations}. Sensitivity test: {verdict}."
        )


def _describe_verdict(sensitivity: Sensitivity) -> str:
    changed = ", ".join(str(choice) for choice in sensitivity.changed_by)
    untested = ", ".join(str(choice) for choice in sensitivity.not_tested)
    if sensitivity.verdict is Verdict.ROBUST:
        return "robust, the direction stays the same with every choice that was tested"
    if sensitivity.verdict is Verdict.SENSITIVE:
        text = f"sensitive, the direction depends on this choice: {changed}"
    else:
        text = "incomplete, no tested choice changes the direction"
    return text + (f", and this could not be tested: {untested}" if untested else "")


def _write_anomalies(step: Step, result: AnomalyResult, findings: Findings) -> None:
    found = sorted(result.anomalies, key=lambda item: -abs(item.score))
    text = f"{len(found)} of {result.months_examined} station months"
    findings.facts["count"] = Fact(f"{step.title}: how many are unusual", text)
    findings.lines.append(f"{step.title}: {text} are unusual.")
    labels: dict[str, int] = {}
    for item in found:
        labels[item.label] = labels.get(item.label, 0) + 1
    if labels:
        parts = [f"{count} {label.replace('_', ' ')}" for label, count in sorted(labels.items())]
        findings.facts["labels"] = Fact(f"{step.title}: what they probably are", ", ".join(parts))
        findings.lines.append(f"What they probably are: {', '.join(parts)}.")
    for item in found[:MAX_EXAMPLES]:
        findings.lines.append(
            f"- {item.name}, {item.month:%B %Y}: {number(item.value, item.unit)} instead of the"
            f" usual {number(item.usual, item.unit)}, {item.label.replace('_', ' ')}"
        )
    if len(found) > MAX_EXAMPLES:
        findings.lines.append(f"These are the {MAX_EXAMPLES} most unusual ones.")


def _write_statistics(step: Step, result: StatisticsResult, findings: Findings) -> None:
    title = step.title
    if result.mean is not None:
        text = number(result.mean, result.mean_unit)
        findings.facts["mean"] = Fact(f"{title}: mean", text)
        if result.mean_low is not None and result.mean_high is not None:
            interval = (
                f"{number(result.mean_low, result.mean_unit)}"
                f" to {number(result.mean_high, result.mean_unit)}"
            )
            meaning = f"{title}: {result.confidence:.0%} interval of the mean"
            findings.facts["mean_interval"] = Fact(meaning, interval)
            text += f" ({result.confidence:.0%} interval {interval})"
        findings.lines.append(f"{title}: mean {text}.")
    for key, item in (("lowest", result.lowest), ("highest", result.highest)):
        if item is not None and not (key == "lowest" and result.wet_days_per_year is not None):
            text = f"{number(item.value, result.unit, digits=1)} on {item.day.day} {item.day:%B %Y}"
            findings.facts[key] = Fact(f"{title}: {key} daily value", text)
            findings.lines.append(f"The {key} daily value was {text}.")
    if result.wet_days_per_year is not None:
        text = f"{result.wet_days_per_year:.0f} days"
        findings.facts["wet_days"] = Fact(f"{title}: days with at least 1 mm per year", text)
        findings.lines.append(f"On average, {text} per year had at least 1 mm.")
    findings.lines.append(f"{result.days_used} of {result.days_expected} days have a value.")


def _write_seasons(step: Step, result: SeasonalResult, findings: Findings) -> None:
    months = sorted((item.mean, item.name) for item in result.months if item.mean is not None)
    for key, extreme in (("lowest", months[:1]), ("highest", months[-1:])):
        for mean, name in extreme:
            text = f"{name} with {number(mean, result.unit, digits=1)}"
            findings.facts[f"{key}_month"] = Fact(
                f"{step.title}: month with the {key} usual value", text
            )
    findings.lines.append(f"{step.title}:")
    for item in [*result.seasons, *result.months]:
        value = "no value" if item.mean is None else number(item.mean, result.unit, digits=1)
        findings.lines.append(f"- {item.name}: {value}")
        if item in result.seasons and item.mean is not None:
            findings.facts[item.name.lower()] = Fact(f"{step.title}: usual {item.name}", value)


def _write_correlation(step: Step, result: CorrelationResult, findings: Findings) -> None:
    for item in result.coefficients:
        value = number(item.pearson, signed=True)
        interval = (
            f"{number(item.pearson_low, signed=True)} to {number(item.pearson_high, signed=True)}"
        )
        findings.facts["correlation"] = Fact(
            f"{step.title}: correlation coefficient",
            value,
            uncertain=item.pearson_low <= 0 <= item.pearson_high,
        )
        findings.facts["correlation_interval"] = Fact(
            f"{step.title}: {result.confidence:.0%} interval of the coefficient", interval
        )
        findings.lines.append(
            f"{step.title}: {value} ({result.confidence:.0%} interval {interval}),"
            f" from {item.months_used} months after removing the seasons."
        )
    findings.limitations.append("A correlation does not show that one thing causes the other.")


def _write_comparison(step: Step, result: CompareResult, findings: Findings) -> None:
    values = (
        ("difference", "ERA5 minus station on average", result.mean_difference, True),
        ("typical", "typical size of a daily difference", result.mean_absolute_difference, False),
    )
    for key, meaning, value, signed in values:
        if value is not None:
            text = number(value, result.unit, signed=signed)
            findings.facts[key] = Fact(f"{step.title}: {meaning}", text)
            findings.lines.append(f"{step.title}: {meaning} {text}.")
    findings.lines.append(
        f"{result.days_compared} of {result.days_expected} days have a value in both sources."
    )
    findings.limitations.append(
        "ERA5 also uses measurements, so agreement does not prove that either source is right."
    )


def _period(step: Step) -> DatePeriod:
    inputs: Any = OPERATIONS[step.operation].inputs.model_validate(step.inputs)
    return DatePeriod(inputs.start, inputs.end)


_WRITERS: Mapping[str, Callable[[Step, Any, Findings], None]] = {
    "trend_analysis": _write_trend,
    "regional_change": _write_study,
    "anomalies": _write_anomalies,
    "statistics": _write_statistics,
    "seasonal_cycle": _write_seasons,
    "correlation": _write_correlation,
    "compare": _write_comparison,
}
