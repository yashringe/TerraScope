"""What the calculations on one monthly series have in common."""

from datetime import date
from enum import StrEnum
from typing import Self
from uuid import UUID

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from terrascope.analytics.monthly import Values, months_of
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import (
    AIR_TEMPERATURE_MEAN,
    PRECIPITATION_SUM,
    VARIABLES,
    VEGETATION_INDEX,
    Variable,
    VariableKind,
)

DAILY_VARIABLES = (AIR_TEMPERATURE_MEAN.name, PRECIPITATION_SUM.name)
MONTHLY_VARIABLES = (*DAILY_VARIABLES, VEGETATION_INDEX.name)
"""Everything that can be turned into monthly values."""

CLIMATE_YEARS = 30
"""A shorter period mixes a lasting change with the usual difference between years."""


class PeriodClass(StrEnum):
    """What a period is long enough for."""

    SHORT = "short_period"
    LONG = "long_period"


class ValidationType(StrEnum):
    """What a check can show."""

    INTERNAL_CONSISTENCY = "internal_consistency"
    REFERENCE_COMPARISON = "reference_comparison"
    INDEPENDENT_VALIDATION = "independent_validation"
    SYNTHETIC_GROUND_TRUTH = "synthetic_ground_truth"


class SeriesInputs(BaseModel):
    """One variable of one location in one dataset version, over whole months."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version_id: UUID = Field(description="Dataset version with daily values")
    location_id: str = Field(max_length=64, examples=["03164"])
    variable: str = Field(max_length=64, examples=["air_temperature_mean"])
    start: date = Field(description="First day, the first of a month", examples=["2015-01-01"])
    end: date = Field(description="Day after the last day", examples=["2026-01-01"])

    @model_validator(mode="after")
    def _is_meaningful(self) -> Self:
        self.require_variable()
        months_of(self.period())
        return self

    def require_variable(self) -> None:
        """Refuse a variable that the operation cannot use."""
        require_monthly(self.variable)

    def period(self) -> DatePeriod:
        """Return the analysed days."""
        return DatePeriod(self.start, self.end)

    def versions(self) -> dict[str, UUID]:
        """Return the dataset versions that the operation reads, by role."""
        return {"observations": self.version_id}


def require_daily(variable: str) -> None:
    """Refuse a variable without daily values."""
    if variable not in DAILY_VARIABLES:
        raise ValueError(f"unknown daily variable, expected one of {sorted(DAILY_VARIABLES)}")


def require_monthly(variable: str) -> None:
    """Refuse a variable without monthly values."""
    if variable not in MONTHLY_VARIABLES:
        raise ValueError(f"unknown variable, expected one of {sorted(MONTHLY_VARIABLES)}")


def classify_period(months: int) -> PeriodClass:
    """Say what a period is long enough for."""
    return PeriodClass.LONG if months >= CLIMATE_YEARS * 12 else PeriodClass.SHORT


def yearly_scale(variable: Variable) -> tuple[float, str]:
    """Return the factor and unit that turn a monthly value into a yearly one.

    Rain adds up over the twelve months of a year, and temperature does not.
    """
    if variable.kind is VariableKind.ACCUMULATION:
        return 12.0, f"{variable.unit} per year"
    return 1.0, variable.unit


def lag_one_correlation(values: np.ndarray) -> float:
    """Return how strongly each value resembles the one before it."""
    centred = values - values.mean()
    squares = float(centred @ centred)
    return float(centred[1:] @ centred[:-1]) / squares if squares > 0 else 0.0


def count_independent(months: int, memory: float) -> float:
    """Return how many independent months a series is worth.

    A warm month is often followed by another one, so 100 months say less than 100 separate
    measurements would. The formula assumes that this memory fades like an AR(1) process.

    Args:
        months: Number of values.
        memory: For a mean, the correlation of each value with the one before it. For the
            correlation of two series, the product of both.
    """
    memory = max(0.0, memory)
    return months * (1 - memory) / (1 + memory)


def require_usable(monthly: Values, variable: str, needed: float, least: int = 0) -> str | None:
    """Return why a series has too few months, or None if it has enough."""
    used, expected = int(monthly.notna().sum()), len(monthly)
    if used < expected * needed:
        return f"only {used} of {expected} months have enough {variable}, {needed:.0%} are needed"
    if used < least:
        return f"only {used} months have a value, and {least} are needed"
    return None


VEGETATION_WARNING = (
    "The vegetation index is an average of a whole region with its fields, forests and towns. It"
    " also changes through harvests, building and the view of the satellite."
    " Years are compared from April to October, because clouds hide most winters."
)


def warnings_about(variable: str) -> list[str]:
    """Return what to consider before trusting any result for a variable."""
    return [VEGETATION_WARNING] if variable == VEGETATION_INDEX.name else []


def variable_of(inputs: SeriesInputs) -> Variable:
    """Return the definition of the analysed variable."""
    return VARIABLES[inputs.variable]
