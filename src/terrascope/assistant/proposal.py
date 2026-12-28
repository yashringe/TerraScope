"""What a reader takes from a conversation: which words ask for what. Nothing is resolved yet."""

import unicodedata
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def require_plain(text: str) -> str:
    """Refuse control characters. The database cannot store all of them, and nobody types them."""
    if any(unicodedata.category(sign) in ("Cc", "Cs") and sign not in "\n\r\t" for sign in text):
        raise ValueError("the text contains control characters")
    return text


Words = Annotated[str, Field(max_length=300), AfterValidator(require_plain)]
"""Copied from a message of the user. Code checks that they are really there."""

MAX_STEPS = 12


class Task(StrEnum):
    """What a user can want."""

    CHANGE = "change"
    STATISTICS = "statistics"
    SEASONS = "seasons"
    CORRELATION = "correlation"
    SOURCE_COMPARISON = "source_comparison"
    UNUSUAL_MONTHS = "unusual_months"
    AVAILABLE_DATA = "available_data"
    UNSUPPORTED = "unsupported"
    UNCLEAR = "unclear"


class Quantity(StrEnum):
    """What can be asked about. ``OTHER`` stands for everything without data."""

    TEMPERATURE = "temperature"
    PRECIPITATION = "precipitation"
    OTHER = "other"


class ProposedVariable(BaseModel):
    """One variable and the words that name it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Quantity
    words: Words


class ProposedStep(BaseModel):
    """One thing to do."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    task: Task
    task_words: Words
    variables: Annotated[list[ProposedVariable], Field(max_length=6)]
    place_words: Annotated[list[Words], Field(max_length=6)]
    period_words: Words | None


class Proposal(BaseModel):
    """Everything that the user wants."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    steps: Annotated[list[ProposedStep], Field(max_length=MAX_STEPS)]
