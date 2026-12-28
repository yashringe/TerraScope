"""Conversations with a known outcome."""

import tomllib
from importlib.resources import files
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from terrascope.analytics.operations import Inputs
from terrascope.assistant.periods import describe_period
from terrascope.assistant.planning import PLAIN_NAMES
from terrascope.assistant.state import Ask, Status
from terrascope.domain.periods import DatePeriod

Fault = Literal[
    "run_fails",
    "retrieval_fails",
    "invalid_result",
    "queue_full",
    "model_down_once",
    "hostile_names",
]


class Turn(BaseModel):
    """One message of the user, and what must follow.

    ``status`` can name several acceptable ones, such as ``waiting|refused``. ``runs`` lists every
    calculation that must be started, such as ``trend_analysis temperature 03987 2015..2025``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    say: str
    status: Annotated[str, Field(pattern=r"^[a-z]+(\|[a-z]+)*$")]
    asks: tuple[Ask, ...] = ()
    runs: tuple[str, ...] = ()

    def accepts(self, status: Status) -> bool:
        """Whether the conversation may be in this status after the turn."""
        return status in self.status.split("|")


class Scenario(BaseModel):
    """One conversation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    category: str
    held_out: bool = False
    fault: Fault | None = None
    turns: tuple[Turn, ...] = Field(min_length=1)


def load_scenarios() -> list[Scenario]:
    """Read all scenarios in a fixed order."""
    scenarios = []
    folder = files("terrascope.evaluation") / "scenarios"
    for file in sorted(folder.iterdir(), key=lambda item: item.name):
        if file.name.endswith(".toml"):
            category = file.name.removesuffix(".toml")
            for item in tomllib.loads(file.read_text("utf-8"))["scenario"]:
                scenarios.append(Scenario(category=category, **item))
    return scenarios


def sign(inputs: Inputs) -> str:
    """Write the inputs of a calculation like the expected runs, so that both can be compared."""
    values: Any = inputs
    first = values.start.isoformat()
    span = f"{first}..{values.end.isoformat()}"
    text = describe_period(DatePeriod(values.start, values.end))
    if text[:4].isdigit() and "-" not in text:
        span = text.replace(" to ", "..")
    if values.operation == "correlation":
        pairs = [
            f"{PLAIN_NAMES[series.variable]}:{series.location_id}"
            for series in (values.first, values.second)
        ]
        return f"correlation {' '.join(pairs)} {span}"
    if values.operation in ("regional_change", "anomalies"):
        names = "+".join(PLAIN_NAMES[name] for name in values.variables)
        return f"{values.operation} {names} DE {span}"
    return f"{values.operation} {PLAIN_NAMES[values.variable]} {values.location_id} {span}"
