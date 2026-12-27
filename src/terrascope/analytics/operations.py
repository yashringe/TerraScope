"""The registry of operations. The API, the command line and the worker all use it."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import BaseModel, Field

from terrascope.analytics.change import TrendInputs, TrendResult, analyse_trend
from terrascope.analytics.compare import CompareInputs, CompareResult, compare_sources
from terrascope.analytics.correlation import CorrelationInputs, CorrelationResult, correlate
from terrascope.analytics.describe import (
    SeasonalInputs,
    SeasonalResult,
    StatisticsInputs,
    StatisticsResult,
    describe,
    describe_seasons,
)
from terrascope.analytics.mean import MeanInputs, MeanResult, calculate_mean
from terrascope.analytics.study import (
    AnomalyInputs,
    AnomalyResult,
    ChangeInputs,
    StudyResult,
    find_unusual_months,
    study_change,
)

Inputs = Annotated[
    MeanInputs
    | CompareInputs
    | StatisticsInputs
    | SeasonalInputs
    | TrendInputs
    | CorrelationInputs
    | AnomalyInputs
    | ChangeInputs,
    Field(discriminator="operation"),
]


@dataclass(frozen=True, slots=True)
class Operation:
    """One calculation with its typed inputs and result.

    ``calculate`` receives the inputs and the table of each dataset version under its role. For a
    panel, it also receives the panel. Every result has a ``reason``, which is null on success,
    and ``warnings``.
    """

    name: str
    summary: str
    inputs: type[BaseModel]
    result: type[BaseModel]
    calculate: Callable[..., Any]


OPERATIONS = {
    operation.name: operation
    for operation in (
        Operation(
            "mean",
            "Mean of a variable at one location over a period",
            MeanInputs,
            MeanResult,
            calculate_mean,
        ),
        Operation(
            "compare",
            "Agreement of an hourly source with a station, over the station's daily windows",
            CompareInputs,
            CompareResult,
            compare_sources,
        ),
        Operation(
            "statistics",
            "Distribution of the daily values at one location, and their mean with uncertainty",
            StatisticsInputs,
            StatisticsResult,
            describe,
        ),
        Operation(
            "seasonal_cycle",
            "Usual value of each calendar month and season at one location",
            SeasonalInputs,
            SeasonalResult,
            describe_seasons,
        ),
        Operation(
            "trend_analysis",
            "Observed change at one location, with uncertainty",
            TrendInputs,
            TrendResult,
            analyse_trend,
        ),
        Operation(
            "correlation",
            "Association of two monthly series after removing the seasons",
            CorrelationInputs,
            CorrelationResult,
            correlate,
        ),
        Operation(
            "anomalies",
            "Unusual months at the stations of a panel, with the evidence for what they are",
            AnomalyInputs,
            AnomalyResult,
            find_unusual_months,
        ),
        Operation(
            "regional_change",
            "Observed change over a panel, and how much the answer depends on the choices made",
            ChangeInputs,
            StudyResult,
            study_change,
        ),
    )
}
