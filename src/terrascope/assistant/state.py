"""Everything that a conversation has settled. It is stored after every transition."""

from datetime import date
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from terrascope.assistant.proposal import Proposal
from terrascope.domain.periods import DatePeriod


class Status(StrEnum):
    """Where a conversation is. The user can write in the last four."""

    COLLECTING = "collecting"
    PLANNING = "planning"
    RETRIEVING = "retrieving"
    EXECUTING = "executing"
    EXPLAINING = "explaining"

    WAITING = "waiting"
    """The assistant has asked something."""

    COMPLETED = "completed"
    REFUSED = "refused"
    FAILED = "failed"


RESTING = frozenset({Status.WAITING, Status.COMPLETED, Status.REFUSED, Status.FAILED})


class Ask(StrEnum):
    """What the assistant can ask for."""

    TASK = "task"
    VARIABLE = "variable"
    PLACE = "place"
    PERIOD = "period"
    CHOICE = "choice"
    """One of several stations."""

    CONSENT = "consent"
    """Yes or no to another period or to a download."""


class Message(BaseModel):
    """One message of the conversation."""

    role: Literal["user", "assistant"]
    text: str


class Period(BaseModel):
    """A period that can be stored. The end is not included."""

    start: date
    end: date

    @classmethod
    def of(cls, period: DatePeriod) -> "Period":
        """Convert the period of the domain."""
        return cls(start=period.start, end=period.end)

    def to_domain(self) -> DatePeriod:
        """Convert to the period of the domain."""
        return DatePeriod(self.start, self.end)


class Substitution(BaseModel):
    """Another period than the user asked for, to which the user agreed."""

    asked: Period
    use: Period


class Retrieval(BaseModel):
    """A station that must be downloaded first."""

    location_id: str
    name: str
    period: Period
    run_id: UUID | None = None


class Offer(BaseModel):
    """What happens if the user says yes."""

    substitution: Substitution | None = None
    retrievals: list[Retrieval] = []


class Option(BaseModel):
    """One of several stations with a similar name."""

    location_id: str
    name: str


class Choice(BaseModel):
    """Stations to choose from."""

    words: str
    options: list[Option]


class Step(BaseModel):
    """One checked calculation."""

    operation: str
    inputs: dict[str, Any]
    title: str
    run_id: UUID | None = None


class Answer(BaseModel):
    """The answer in its parts. Only the summary can come from a language model."""

    summary: str | None = Field(description="Written by a language model and checked by code")
    results: list[str]
    limitations: list[str]
    sources: list[str]
    reports: list[UUID] = Field(default=[], description="Runs that have a report")

    def to_text(self) -> str:
        """Join the parts."""
        blocks = [self.summary] if self.summary else []
        blocks.append("\n".join(self.results))
        if self.limitations:
            blocks.append("Keep in mind:\n" + "\n".join(f"- {item}" for item in self.limitations))
        if self.sources:
            blocks.append("\n".join(self.sources))
        return "\n\n".join(blocks)


class State(BaseModel):
    """One conversation."""

    status: Status = Status.COLLECTING
    messages: list[Message] = []
    request_start: int = Field(default=0, description="First message of the current request")
    proposal: Proposal | None = None
    asks: list[Ask] = []
    offer: Offer | None = None
    choice: Choice | None = None
    substitutions: list[Substitution] = []
    chosen: dict[str, str] = Field(default={}, description="Station ID by the words for it")
    retrievals: list[Retrieval] = []
    steps: list[Step] = []
    notes: list[str] = Field(default=[], description="Assumptions that the answer must name")
    answer: Answer | None = None

    def reply(self, status: Status, text: str) -> None:
        """Say something, and wait for the user."""
        self.status = status
        self.messages.append(Message(role="assistant", text=text))

    def user_messages(self) -> list[tuple[int, str]]:
        """Return the messages of the user with their positions, newest first."""
        found = [(n, m.text) for n, m in enumerate(self.messages) if m.role == "user"]
        return found[::-1]
