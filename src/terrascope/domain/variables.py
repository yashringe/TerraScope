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

    composite_days: int | None = None
    """Set if one value stands for several days, because a satellite rarely sees the ground."""

    season: tuple[int, ...] = tuple(range(1, 13))
    """The months of the year, in one piece, that comparisons between years use."""


AIR_TEMPERATURE = Variable("air_temperature", "degC", VariableKind.STATE, -60.0, 50.0)
"""The temperature at one moment. It stands for the interval that starts at that moment."""

AIR_TEMPERATURE_MEAN = Variable("air_temperature_mean", "degC", VariableKind.STATE, -60.0, 45.0)
PRECIPITATION_SUM = Variable("precipitation_sum", "mm", VariableKind.ACCUMULATION, 0.0, 400.0)

GROWING_SEASON = tuple(range(4, 11))
"""April to October. In a German winter, clouds, snow and a low sun hide the plants in most years,
so the few winters with an image would decide about the result."""

VEGETATION_INDEX = Variable(
    "vegetation_index",
    "1",
    VariableKind.STATE,
    -0.2,
    1.0,
    composite_days=16,
    season=GROWING_SEASON,
)
"""NDVI: how much more near-infrared than red light a surface reflects. Dense green plants are
near 0.9, bare soil is near 0.1, and water is below zero."""

VEGETATION_INDEX_AREA = Variable(
    "vegetation_index_area", "1", VariableKind.STATE, 0.0, 1.0, composite_days=16
)
"""Share of a region whose pixels were good enough for its vegetation index."""

VARIABLES: dict[str, Variable] = {
    v.name: v
    for v in (
        AIR_TEMPERATURE,
        AIR_TEMPERATURE_MEAN,
        PRECIPITATION_SUM,
        VEGETATION_INDEX,
        VEGETATION_INDEX_AREA,
    )
}
