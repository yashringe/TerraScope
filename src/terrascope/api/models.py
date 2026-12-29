"""Request and response bodies. They are part of the public contract of the API."""

from datetime import date, datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from terrascope.assistant.state import Answer, Ask, Message, Status, Step
from terrascope.assistant.workflow import MAX_MESSAGE, check_message
from terrascope.domain.geography import Point
from terrascope.domain.lifecycle import AttemptOutcome, FileState, RunStatus, VersionState
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import VariableKind
from terrascope.providers.base import RetrievalRequest
from terrascope.services.provenance import Reproducibility


class Variable(BaseModel):
    """A canonical variable. Every value of it has this unit."""

    name: str
    unit: str
    kind: VariableKind


class Dataset(BaseModel):
    """A source of data with the licence that applies to everything derived from it."""

    id: str
    title: str
    provider: str
    origin: str
    licence: str
    attribution: str
    documentation_url: str
    variables: list[str]
    version_count: int
    first_interval_start: datetime | None
    last_interval_end: datetime | None


class Version(BaseModel):
    """An immutable set of observations."""

    id: UUID
    dataset_id: str
    run_id: UUID = Field(description="Run that created the version")
    location_id: str | None = Field(description="Place that was requested")
    state: VersionState
    schema_version: str
    content_hash: str | None
    row_count: int | None
    first_interval_start: datetime | None
    last_interval_end: datetime | None
    failure_reason: str | None
    created_at: datetime
    origin: str
    licence: str
    attribution: str
    files_intact: bool = Field(description="False if a file is missing or damaged")


class File(BaseModel):
    """One Parquet file of a version."""

    path: str
    state: FileState
    size_bytes: int
    sha256: str | None


class VersionDetail(Version):
    """A version with its files and the facts needed to interpret it."""

    summary: dict[str, Any]
    files: list[File]


class Run(BaseModel):
    """One piece of work and its status."""

    id: UUID
    kind: str
    parameters: dict[str, Any]
    status: RunStatus
    current_attempt: int
    code_version: str
    parent_id: UUID | None = Field(description="Run that this one repeats")
    output_version_id: UUID | None
    error: str | None
    cancel_requested_at: datetime | None
    created_at: datetime
    finished_at: datetime | None


class Attempt(BaseModel):
    """One execution of a run."""

    number: int
    started_at: datetime
    ended_at: datetime | None
    outcome: AttemptOutcome | None
    error: str | None


class RunDetail(Run):
    """A run with its result and all its attempts."""

    result: dict[str, Any] | None = Field(description="Only for an analysis or a panel")
    attempts: list[Attempt]


class Software(BaseModel):
    """What performed the work."""

    hash: str = Field(description="Identifies this combination")
    terrascope: str
    source_hash: str = Field(description="Hash of the source code, also between releases")
    python: str
    system: str
    machine: str
    packages: dict[str, str]


class Download(BaseModel):
    """A file as the provider delivered it."""

    url: str
    role: str
    sha256: str
    size_bytes: int
    retrieved_at: datetime
    stored: bool = Field(description="Whether TerraScope still has it")


class Input(BaseModel):
    """A dataset version that a run read, and how that version was made."""

    role: str
    version: Version
    provenance: "Provenance"


class Provenance(BaseModel):
    """Everything needed to judge and repeat a run."""

    run: RunDetail
    software: Software | None = Field(description="Null if nothing has worked on the run")
    inputs: list[Input]
    downloads: list[Download]
    reproducibility: Reproducibility | None = Field(
        description="stored: can be repeated exactly. download_again: depends on the provider"
    )


class Operation(BaseModel):
    """A calculation, with the JSON Schemas of what it needs and returns."""

    name: str
    summary: str
    inputs: dict[str, Any]
    result: dict[str, Any]


class Operations(BaseModel):
    """All calculations."""

    items: list[Operation]


class Datasets(BaseModel):
    """All datasets."""

    items: list[Dataset]


class Versions(BaseModel):
    """A page of versions, newest first."""

    items: list[Version]
    next_cursor: str | None


class Runs(BaseModel):
    """A page of runs, newest first."""

    items: list[Run]
    next_cursor: str | None


class Variables(BaseModel):
    """The controlled vocabulary."""

    items: list[Variable]


class IngestionRequest(BaseModel):
    """Observations to retrieve."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: Literal["dwd-daily-kl", "era5-hourly", "modis-ndvi-16day", "viirs-ndvi-16day"]
    location_id: str = Field(
        max_length=64, description="A station, or a state such as DE-HE", examples=["03164"]
    )
    start: date = Field(description="First day", examples=["1991-01-01"])
    end: date = Field(description="Day after the last day", examples=["2026-01-01"])
    latitude: float | None = Field(
        default=None, ge=-90, le=90, description="Only for era5-hourly", examples=[None]
    )
    longitude: float | None = Field(
        default=None, ge=-180, le=180, description="Only for era5-hourly", examples=[None]
    )

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("a position needs both a latitude and a longitude")
        self.to_domain()
        return self

    def to_domain(self) -> RetrievalRequest:
        """Convert to the request that providers understand."""
        point = None
        if self.latitude is not None and self.longitude is not None:
            point = Point(self.latitude, self.longitude)
        return RetrievalRequest(self.location_id, DatePeriod(self.start, self.end), point)


class PanelIngestionRequest(BaseModel):
    """A source and period to retrieve for every station of a panel."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: Literal["dwd-daily-kl", "era5-hourly"]
    start: date = Field(description="First day", examples=["2015-01-01"])
    end: date = Field(description="Day after the last day", examples=["2026-01-01"])
    candidates: bool = Field(
        default=False, description="Also the suitable stations that were not chosen"
    )

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        self.period()
        return self

    def period(self) -> DatePeriod:
        """Return the requested days."""
        return DatePeriod(self.start, self.end)


class PanelProgress(BaseModel):
    """How many stations of a panel are in one status."""

    dataset_id: str
    start: date
    end: date
    status: RunStatus
    stations: int


class PanelIngestions(BaseModel):
    """The state of all ingestions of a panel. Only the newest run of each station counts."""

    items: list[PanelProgress]


class Health(BaseModel):
    """Whether the API can answer requests."""

    status: Literal["ok", "unavailable"]
    problems: list[str]
    workers: int | None = Field(description="Workers seen in the last 30 seconds")


class Question(BaseModel):
    """What the user writes."""

    model_config = ConfigDict(extra="forbid")

    message: Annotated[str, AfterValidator(check_message)] = Field(
        min_length=1, max_length=MAX_MESSAGE, examples=["Did it get warmer in Kiel?"]
    )


class Conversation(BaseModel):
    """A conversation with the assistant."""

    id: UUID
    status: Status = Field(
        description="Ask again while it is collecting, planning, retrieving, executing or"
        " explaining. In every other status, the user is next"
    )
    messages: list[Message]
    asks: list[Ask] = Field(description="What the assistant needs to know")
    steps: list[Step] = Field(description="The checked plan with the runs that belong to it")
    answer: Answer | None
    run_id: UUID = Field(description="Run that works on the newest message")
    tokens: int = Field(description="Used by the language model in this conversation")


class Problem(BaseModel):
    """An error in the Problem Details format (RFC 9457)."""

    type: str = "about:blank"
    title: str
    status: int
    detail: str
    code: str = Field(description="Stable name for programs")
    errors: list[dict[str, Any]] | None = None
