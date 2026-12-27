"""Controlled vocabulary of environmental variables."""

from dataclasses import dataclass
from enum import StrEnum


class VariableKind(StrEnum):
    """How a variable behaves over time, which decides how it may be aggregated."""

    STATE = "state"
    """An instantaneous condition such as temperature. Averaged, never summed."""

    ACCUMULATION = "accumulation"
    """An amount collected over an interval such as rainfall. Summed, never averaged."""


@dataclass(frozen=True, slots=True)
class Variable:
    """Definition of a canonical variable. The unit belongs here, not to each value."""

    name: str
    unit: str
    kind: VariableKind
    lowest: float
    highest: float
    """Values outside these limits are physically implausible at the surface in Germany. They
    are reported and never removed."""


AIR_TEMPERATURE = Variable("air_temperature", "degC", VariableKind.STATE, -60.0, 50.0)
"""The temperature at one moment. It stands for the interval that starts at that moment."""

AIR_TEMPERATURE_MEAN = Variable("air_temperature_mean", "degC", VariableKind.STATE, -60.0, 45.0)
PRECIPITATION_SUM = Variable("precipitation_sum", "mm", VariableKind.ACCUMULATION, 0.0, 400.0)

VARIABLES: dict[str, Variable] = {
    v.name: v for v in (AIR_TEMPERATURE, AIR_TEMPERATURE_MEAN, PRECIPITATION_SUM)
}
