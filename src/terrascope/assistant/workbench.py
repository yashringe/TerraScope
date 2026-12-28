"""What the assistant may do. Everything else is out of its reach."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from terrascope.analytics.operations import Inputs
from terrascope.assistant.words import StationInfo
from terrascope.domain.lifecycle import RunStatus
from terrascope.domain.periods import DatePeriod


@dataclass(frozen=True, slots=True)
class DatasetInfo:
    """One dataset with the extent of what is stored."""

    dataset_id: str
    title: str
    variables: tuple[str, ...]
    versions: int
    period: DatePeriod | None


@dataclass(frozen=True, slots=True)
class Outcome:
    """How a run ended, or that it has not."""

    status: RunStatus
    result: dict[str, Any] | None = None
    attributions: Sequence[str] = ()


class Workbench(Protocol):
    """Access to data and calculations. The assistant never touches storage itself."""

    def panel_id(self) -> UUID | None:
        """Return the newest panel, which stands for Germany."""
        ...

    def stations(self) -> Sequence[StationInfo]:
        """Return all stations that can be named."""
        ...

    def datasets(self) -> Sequence[DatasetInfo]:
        """Return the catalogue."""
        ...

    def panel_period(self, dataset_id: str) -> DatePeriod | None:
        """Return the days that are stored for every station of the panel."""
        ...

    def station_period(self, dataset_id: str, station: StationInfo) -> DatePeriod | None:
        """Return the longest stored period of a station."""
        ...

    def find_version(
        self, dataset_id: str, station: StationInfo, period: DatePeriod
    ) -> UUID | None:
        """Return the newest version that covers a period."""
        ...

    def submit(self, inputs: Inputs, key: str) -> UUID:
        """Start a calculation. The same key returns the same run."""
        ...

    def retrieve(self, station: StationInfo, period: DatePeriod, key: str) -> UUID:
        """Start the download of one DWD station. The same key returns the same run."""
        ...

    def outcome(self, run_id: UUID) -> Outcome:
        """Look at a run."""
        ...
