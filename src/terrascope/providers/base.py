"""The contract that every data provider implements.

A retrieval has three separate stages. ``plan`` decides what to download and what it costs,
``fetch`` performs the I/O, and ``read`` is a pure function from bytes to observations.
Keeping ``read`` pure is what makes it testable offline and lets stored raw data be parsed
again when the canonical schema changes.
"""

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Protocol

import pyarrow as pa

from terrascope.domain.geography import Point
from terrascope.domain.periods import DatePeriod


class Origin(StrEnum):
    """How the values came to exist. Synthetic data must never pass for measurements."""

    OBSERVED = "observed"
    REANALYSIS = "reanalysis"
    SATELLITE = "satellite"
    SYNTHETIC = "synthetic"


@dataclass(frozen=True, slots=True)
class DatasetDescription:
    """What a provider offers, including the attribution every report must carry."""

    dataset_id: str
    title: str
    provider: str
    origin: Origin
    variables: tuple[str, ...]
    licence: str
    attribution: str
    documentation_url: str


@dataclass(frozen=True, slots=True)
class Limit:
    """The highest total cost of all downloads within a span of time."""

    seconds: int
    cost: float


@dataclass(frozen=True, slots=True)
class RetrievalRequest:
    """Observations wanted for one location and period."""

    location_id: str
    period: DatePeriod
    point: Point | None = None
    """Needed by gridded sources, which know coordinates but no stations."""


@dataclass(frozen=True, slots=True)
class Chunk:
    """One planned download. It is the unit of retry and resumption."""

    location_id: str
    url: str
    role: str
    estimated_bytes: int
    cost: float = 1.0
    """How much of the provider's limits it uses."""

    is_final: bool = False
    """Whether the content behind this address will not change, so one download is enough."""


@dataclass(frozen=True, slots=True)
class RawObject:
    """Bytes exactly as received, with what is needed to identify and re-request them."""

    chunk: Chunk
    content: bytes = field(repr=False)
    retrieved_at: datetime

    @property
    def sha256(self) -> str:
        """Content address of the raw bytes."""
        return hashlib.sha256(self.content).hexdigest()


@dataclass(frozen=True, slots=True)
class MeasurementRegime:
    """A span in which a variable was measured in one consistent way at one location.

    A change of regime can shift the values without any change in the environment.
    """

    variable: str
    first_day: date
    last_day: date | None
    method: str


@dataclass(frozen=True, slots=True)
class LocationPeriod:
    """Where a station stood during a span of time. Stations move."""

    first_day: date
    last_day: date | None
    latitude: float
    longitude: float
    elevation_m: float


@dataclass(frozen=True, slots=True)
class ParsedData:
    """Canonical observations with the station history needed to interpret them."""

    observations: pa.Table
    regimes: tuple[MeasurementRegime, ...]
    location_history: tuple[LocationPeriod, ...]
    unmeasured_rows: dict[str, int]
    """Per variable, source rows left out because the station did not measure it that day."""


@dataclass(frozen=True, slots=True)
class MergeResult:
    """Observations merged from all chunks, with a record of what the merge replaced."""

    observations: pa.Table
    replaced_rows: int
    changed_values: int
    """How many replaced rows had a different value or were missing on one side only."""


@dataclass(frozen=True, slots=True)
class Reading:
    """Everything that the files of one request say."""

    parts: Sequence[ParsedData]
    """What is known about each file, in the order of the files."""

    merged: MergeResult
    details: dict[str, Any] = field(default_factory=dict)
    """How the values were made from the files, if that is not obvious."""


class Provider(Protocol):
    """Interface between TerraScope and one external data source."""

    def describe(self) -> DatasetDescription:
        """Return dataset metadata without any network access."""
        ...

    def limits(self) -> Sequence[Limit]:
        """Return the limits that TerraScope keeps to. Empty if the provider states none."""
        ...

    def check(self, request: RetrievalRequest) -> None:
        """Reject a request that can never succeed, without any network access.

        Raises:
            PermanentProviderError: With a reason the user can act on.
        """
        ...

    def plan(self, request: RetrievalRequest) -> Sequence[Chunk]:
        """Decide which downloads answer the request, and estimate their size."""
        ...

    def fetch(self, chunk: Chunk) -> RawObject:
        """Download one chunk."""
        ...

    def read(self, raw: Iterable[RawObject], period: DatePeriod) -> Reading:
        """Convert the files, given in the order of ``plan``, to canonical observations.

        Must not perform I/O itself. The files arrive one after the other, so that they do not
        all have to be in memory.
        """
        ...


class SeparateFiles(Protocol):
    """A provider whose files can be understood one by one."""

    def parse(self, raw: RawObject, period: DatePeriod) -> ParsedData:
        """Convert one file to canonical observations."""
        ...

    def combine(self, tables: Sequence[pa.Table]) -> MergeResult:
        """Merge the tables of all files, given in the order of ``plan``."""
        ...


def read_separately(
    provider: SeparateFiles, raw: Iterable[RawObject], period: DatePeriod
) -> Reading:
    """Parse every file by itself and merge the results."""
    parts = [provider.parse(item, period) for item in raw]
    return Reading(parts, provider.combine([part.observations for part in parts]))
