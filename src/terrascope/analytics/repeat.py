"""Does a repeated run give the same result?"""

import math
from collections.abc import Iterator
from typing import Any

from pydantic import BaseModel, Field

TOLERANCE = 1e-9
"""Relative. Another processor may round the last digits differently."""

MAX_EXAMPLES = 20


class Repetition(BaseModel):
    """The comparison of two results, value by value."""

    matches: bool
    tolerance: float = TOLERANCE
    values_compared: int
    values_different: int
    largest_difference: float = Field(description="Relative, among all numbers in both results")
    examples: list[str] = Field(description="Where the first different values are")


def compare_results(first: dict[str, Any], second: dict[str, Any]) -> Repetition:
    """Compare every value of two results."""
    before, after = dict(_flatten(first)), dict(_flatten(second))
    different = []
    largest = 0.0
    for path in {**before, **after}:
        if path not in before or path not in after:
            different.append(path)
            continue
        a, b = before[path], after[path]
        if _is_number(a) and _is_number(b):
            difference = abs(a - b) / max(abs(a), abs(b)) if a != b else 0.0
            largest = max(largest, difference)
            if not math.isclose(a, b, rel_tol=TOLERANCE):
                different.append(path)
        elif a != b:
            different.append(path)
    return Repetition(
        matches=not different,
        values_compared=len({**before, **after}),
        values_different=len(different),
        largest_difference=largest,
        examples=different[:MAX_EXAMPLES],
    )


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _flatten(value: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    """Yield every single value with its position, such as ``findings.0.unit``."""
    if isinstance(value, dict | list):
        items = value.items() if isinstance(value, dict) else enumerate(value)
        for key, item in items:
            yield from _flatten(item, f"{path}.{key}" if path else str(key))
        if not value:
            yield path, None
    else:
        yield path, value
