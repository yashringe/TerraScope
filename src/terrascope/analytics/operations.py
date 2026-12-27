"""The registry of operations. The API, the command line and the worker all use it."""

from collections.abc import Callable
from dataclasses import dataclass

import pyarrow as pa

from terrascope.analytics.mean import MeanInputs, MeanResult, calculate_mean

Inputs = MeanInputs
"""Becomes a union, told apart by ``operation``, when there is a second operation."""

Result = MeanResult


@dataclass(frozen=True, slots=True)
class Operation:
    """One calculation with its typed inputs and result."""

    name: str
    summary: str
    inputs: type[Inputs]
    result: type[Result]
    calculate: Callable[[Inputs, pa.Table], Result]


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
    )
}
