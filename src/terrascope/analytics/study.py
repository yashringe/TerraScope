"""How one or more variables changed over the panel, and how much the answer depends on choices."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Literal, Self
from uuid import UUID

import pandas as pd
import pyarrow as pa
from pydantic import BaseModel, ConfigDict, Field, model_validator

from terrascope.analytics.align import pair_daily_values
from terrascope.analytics.anomalies import Anomaly, detect_anomalies, find_problems
from terrascope.analytics.change import ChangeEstimate, estimate_change, slope_per_decade
from terrascope.analytics.correlation import Coefficient, correlate_anomalies
from terrascope.analytics.monthly import (
    MIN_WEIGHT,
    Values,
    anomalies_of,
    average_region,
    daily_values,
    normals_of,
    select_months,
    to_monthly,
    to_yearly,
)
from terrascope.analytics.panel import Band, PanelResult
from terrascope.analytics.sensitivity import (
    SHIFTS_YEARS,
    Choice,
    Comparison,
    Sensitivity,
    Variant,
    candidates_of,
    compare,
    not_made,
    relax,
    run_experiment,
    weights_of,
)
from terrascope.analytics.series import (
    DAILY_VARIABLES,
    ValidationType,
    require_daily,
    yearly_scale,
)
from terrascope.domain.geography import Point
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import VARIABLES, Variable

STATIONS = "dwd-daily-kl"
MODEL = "era5-hourly"


class PanelInputs(BaseModel):
    """A panel, the analysed years and what counts as normal."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    panel_id: UUID = Field(description="Run that chose the panel")
    variables: tuple[str, ...] = Field(default=DAILY_VARIABLES, min_length=1, max_length=2)
    start: date = Field(default=date(2015, 1, 1), description="First day, a 1 January")
    end: date = Field(default=date(2026, 1, 1), description="Day after the last day")
    reference_start: date = Field(default=date(1991, 1, 1), description="First normal day")
    reference_end: date = Field(default=date(2021, 1, 1), description="Day after the last one")

    @model_validator(mode="after")
    def _is_meaningful(self) -> Self:
        for variable in self.variables:
            require_daily(variable)
        if len(set(self.variables)) < len(self.variables):
            raise ValueError("a variable is named twice")
        for period in (self.period(), self.reference()):
            if {(day.month, day.day) for day in (period.start, period.end)} != {(1, 1)}:
                raise ValueError("the periods must consist of whole years")
        return self

    def period(self) -> DatePeriod:
        """Return the analysed days."""
        return DatePeriod(self.start, self.end)

    def reference(self) -> DatePeriod:
        """Return the days that define what is normal."""
        return DatePeriod(self.reference_start, self.reference_end)

    def widest(self) -> DatePeriod:
        """Return the shortest period that contains both."""
        return DatePeriod(min(self.start, self.reference_start), max(self.end, self.reference_end))


class AnomalyInputs(PanelInputs):
    """Where to look for unusual months."""

    operation: Literal["anomalies"] = "anomalies"


class ChangeInputs(PanelInputs):
    """Which regional change to study."""

    operation: Literal["regional_change"] = "regional_change"
    panels: int = Field(default=500, ge=20, le=2000, description="Random panels to compare with")
    seed: int = Field(default=1, ge=0, description="Start of the random numbers")


@dataclass(frozen=True, slots=True)
class Need:
    """Data that an analysis of a panel reads."""

    role: str
    dataset_id: str
    location_id: str
    point: Point
    period: DatePeriod
    required: bool


class AnomalyResult(BaseModel):
    """All unusual months of the panel."""

    reason: str | None = None
    months_examined: int
    anomalies: list[Anomaly]
    warnings: list[str]


class YearValue(BaseModel):
    """The deviation of one year from normal."""

    year: int
    anomaly: float


class MonthValue(BaseModel):
    """One month of the regional series."""

    month: date = Field(description="First day of the month")
    anomaly: float | None


class CalendarMonth(BaseModel):
    """The usual value of one calendar month, in both periods."""

    month: int
    reference: float | None
    period: float | None


class StationChange(BaseModel):
    """The change at one station, with what a map needs."""

    location_id: str
    name: str
    state: str
    band: Band
    latitude: float
    longitude: float
    per_decade: float | None


class SourceAgreement(BaseModel):
    """The same stations and days in both sources, against the same reference."""

    validation_type: ValidationType = Field(
        default=ValidationType.INTERNAL_CONSISTENCY,
        description="The sources share inputs, so agreement does not show that either is right",
    )
    stations: int
    station_per_decade: float | None
    model_per_decade: float | None
    correlation: Coefficient | None = Field(description="Of the monthly anomalies")


class Finding(BaseModel):
    """Everything about one variable."""

    variable: str
    unit: str = Field(description="Amounts are given for a whole year")
    change: ChangeEstimate
    normal: float | None = Field(description="Regional mean of the reference period, per year")
    months: list[MonthValue] = Field(description="Anomalies of single months, not of a year")
    years: list[YearValue]
    calendar: list[CalendarMonth]
    stations: list[StationChange]
    agreement: SourceAgreement | None = Field(description="Null if ERA5 has not been retrieved")
    sensitivity: Sensitivity | None = Field(description="Null if there is no estimate")
    months_examined: int
    anomalies: list[Anomaly]


class StudyResult(BaseModel):
    """The findings of a study."""

    reason: str | None = Field(description="Why a finding is missing")
    stations: int
    stations_with_model: int
    findings: list[Finding]
    warnings: list[str]


@dataclass(frozen=True, slots=True)
class Study:
    """A finished study with everything that its report needs."""

    run_id: UUID
    inputs: ChangeInputs
    panel: PanelResult
    result: StudyResult
    attributions: list[str]


@dataclass(slots=True)
class _Data:
    """The monthly values of one variable."""

    monthly: pd.DataFrame
    pairs: dict[str, pd.DataFrame]
    problems: dict[str, dict[pd.Period, list[str]]]


def list_needs(inputs: PanelInputs, panel: PanelResult) -> Iterator[Need]:
    """Name the data that an analysis reads. Only the stations of the panel are required."""
    members = {member.location_id for member in panel.members}
    stations = {member.location_id: member.point for member in panel.members}
    if isinstance(inputs, ChangeInputs):
        for station in (*candidates_of(panel), *relax(panel).members):
            stations.setdefault(station.location_id, station.point)
    for location_id, point in stations.items():
        required = location_id in members
        role = f"station:{location_id}"
        yield Need(role, STATIONS, location_id, point, inputs.widest(), required)
    for member in panel.members:
        role = f"model:{member.location_id}"
        yield Need(role, MODEL, member.location_id, member.point, inputs.period(), required=False)


def find_unusual_months(
    inputs: AnomalyInputs, tables: Mapping[str, pa.Table], panel: PanelResult
) -> AnomalyResult:
    """Find and label the unusual months of every station of the panel."""
    found: list[Anomaly] = []
    examined = 0
    for name, data in _read(inputs, tables, panel).items():
        found += _detect(inputs, data, panel, VARIABLES[name])
        examined += _count_months(inputs, data, panel)
    return AnomalyResult(months_examined=examined, anomalies=found, warnings=[])


def study_change(
    inputs: ChangeInputs, tables: Mapping[str, pa.Table], panel: PanelResult
) -> StudyResult:
    """Estimate the regional change of each variable, and test how fragile the answer is."""
    data = _read(inputs, tables, panel)
    findings = [_study(inputs, data[name], panel, VARIABLES[name]) for name in inputs.variables]
    reasons = [f"{f.variable}: {f.change.reason}" for f in findings if f.change.reason]
    return StudyResult(
        reason="; ".join(reasons) or None,
        stations=len(panel.members),
        stations_with_model=sum(f"model:{m.location_id}" in tables for m in panel.members),
        findings=findings,
        warnings=[],
    )


def _read(
    inputs: PanelInputs, tables: Mapping[str, pa.Table], panel: PanelResult
) -> dict[str, _Data]:
    """Reduce every version to months before the next one is read, which keeps memory small."""
    # Two more years on each side let the experiment move the boundaries.
    shift = max(SHIFTS_YEARS)
    widest = inputs.widest()
    wider = DatePeriod(
        min(widest.start, inputs.start.replace(year=inputs.start.year - shift)),
        max(widest.end, inputs.end.replace(year=inputs.end.year + shift)),
    )
    columns: dict[str, dict[str, Values]] = {name: {} for name in inputs.variables}
    result = {name: _Data(pd.DataFrame(), {}, {}) for name in inputs.variables}
    members = {member.location_id for member in panel.members}
    for role in sorted(tables):
        kind, _, location_id = role.partition(":")
        if kind != "station":
            continue
        table = tables[role]
        model = tables.get(f"model:{location_id}")
        for name in inputs.variables:
            variable = VARIABLES[name]
            daily = daily_values(table, location_id, variable)
            columns[name][location_id] = to_monthly(daily, variable, wider)
            if location_id not in members:
                continue
            result[name].problems[location_id] = find_problems(daily, variable)
            if model is not None:
                pairs = pair_daily_values(table, model, location_id, variable, inputs.period())
                both = pair_monthly_anomalies(pairs, variable, inputs.period())
                if both.notna().any(axis=None):
                    result[name].pairs[location_id] = both
    for name, monthly in columns.items():
        result[name].monthly = pd.DataFrame(monthly)
    return result


def pair_monthly_anomalies(
    pairs: pd.DataFrame, variable: Variable, period: DatePeriod
) -> pd.DataFrame:
    """Return monthly anomalies of both sources, from the days that both have."""
    both = pairs.dropna()
    monthly = pd.DataFrame(
        {name: to_monthly(both[name], variable, period) for name in ("station", "other")}
    )
    return anomalies_of(monthly, period)


def _study(inputs: ChangeInputs, data: _Data, panel: PanelResult, variable: Variable) -> Finding:
    period, reference = inputs.period(), inputs.reference()
    weights = weights_of(panel.members)
    monthly = data.monthly[list(weights.index)]
    anomalies = anomalies_of(monthly, reference)
    regional = average_region(select_months(anomalies, inputs.widest()), weights)
    change = estimate_change(select_months(regional, period), variable, inputs.seed)
    normal = average_region(normals_of(monthly, reference), weights)
    current = average_region(normals_of(monthly, period), weights)
    scale, unit = yearly_scale(variable)
    agreement, source = _compare_sources(data, weights, variable, change.per_decade)
    sensitivity = None
    if change.per_decade is not None:
        sensitivity = run_experiment(
            change.per_decade,
            data.monthly,
            panel,
            variable,
            period,
            reference,
            source,
            inputs.panels,
            inputs.seed,
        )
    years = to_yearly(regional).dropna() * scale
    return Finding(
        variable=variable.name,
        unit=unit,
        change=change,
        normal=_or_none(normal.mean(skipna=False) * scale),
        months=[
            MonthValue(month=month.start_time.date(), anomaly=_or_none(value))
            for month, value in zip(pd.PeriodIndex(regional.index), regional, strict=True)
        ],
        years=[YearValue(year=int(str(year)), anomaly=value) for year, value in years.items()],
        calendar=[
            CalendarMonth(
                month=month,
                reference=_or_none(normal[month]),
                period=_or_none(current[month]),
            )
            for month in range(1, 13)
        ],
        stations=[
            StationChange(
                location_id=member.location_id,
                name=member.name,
                state=member.state,
                band=member.band,
                latitude=member.latitude,
                longitude=member.longitude,
                per_decade=slope_per_decade(
                    select_months(anomalies[member.location_id], period), variable
                ),
            )
            for member in panel.members
        ],
        agreement=agreement,
        sensitivity=sensitivity,
        months_examined=_count_months(inputs, data, panel),
        anomalies=_detect(inputs, data, panel, variable),
    )


def _compare_sources(
    data: _Data,
    weights: "pd.Series[float]",
    variable: Variable,
    main: float | None,
) -> tuple[SourceAgreement | None, Comparison]:
    """Compare the regional change in both sources, over the stations and days that both have."""
    shared = weights[[name for name in weights.index if name in data.pairs]]
    if shared.sum() < weights.sum() * MIN_WEIGHT:
        reason = f"ERA5 has values for only {len(shared)} of {len(weights)} stations"
        return None, not_made(Choice.SOURCE, reason)
    station, model = (
        average_region(
            pd.DataFrame({name: pair[column] for name, pair in data.pairs.items()}), shared
        )
        for column in ("station", "other")
    )
    agreement = SourceAgreement(
        stations=len(shared),
        station_per_decade=slope_per_decade(station, variable),
        model_per_decade=slope_per_decade(model, variable),
        correlation=correlate_anomalies(station, model),
    )
    if main is None or agreement.station_per_decade is None or agreement.model_per_decade is None:
        return agreement, not_made(Choice.SOURCE, "too few months have values in both sources")
    where = f"at {len(shared)} stations, on the days that both sources have"
    variants = [
        Variant(label=f"DWD {where}", per_decade=agreement.station_per_decade),
        Variant(label=f"ERA5 {where}", per_decade=agreement.model_per_decade),
    ]
    return agreement, compare(Choice.SOURCE, main, variants)


def _detect(
    inputs: PanelInputs, data: _Data, panel: PanelResult, variable: Variable
) -> list[Anomaly]:
    return detect_anomalies(
        data.monthly[[member.location_id for member in panel.members]],
        panel.members,
        variable,
        inputs.period(),
        inputs.reference(),
        data.problems,
        {name: (pair["station"], pair["other"]) for name, pair in data.pairs.items()},
    )


def _count_months(inputs: PanelInputs, data: _Data, panel: PanelResult) -> int:
    members = [member.location_id for member in panel.members]
    return int(select_months(data.monthly[members], inputs.period()).notna().sum().sum())


def _or_none(value: float) -> float | None:
    return None if pd.isna(value) else float(value)
