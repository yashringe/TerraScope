"""The registry of operations. The API, the command line and the worker all use it."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

import pyarrow as pa
from pydantic import Field

from terrascope.analytics.compare import CompareInputs, CompareResult, compare_sources
from terrascope.analytics.mean import MeanInputs, MeanResult, calculate_mean

Inputs = Annotated[MeanInputs | CompareInputs, Field(discriminator="operation")]
Result = MeanResult | CompareResult


@dataclass(frozen=True, slots=True)
class Operation[I: MeanInputs | CompareInputs, R: Result]:
    """One calculation with its typed inputs and result.

    ``calculate`` receives the table of each dataset version under the role that the inputs give it.
    """

    name: str
    summary: str
    inputs: type[I]
    result: type[R]
    calculate: Callable[[I, dict[str, pa.Table]], R]


OPERATIONS: dict[str, Operation[Any, Any]] = {
    "mean": Operation(
        "mean",
        "Mean of a variable at one location over a period",
        MeanInputs,
        MeanResult,
        calculate_mean,
    ),
    "compare": Operation(
        "compare",
        "Agreement of an hourly source with a station, over the station's daily windows",
        CompareInputs,
        CompareResult,
        compare_sources,
    ),
}
