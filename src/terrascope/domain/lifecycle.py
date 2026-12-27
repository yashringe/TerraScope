"""States of runs, dataset versions and stored files."""

from enum import StrEnum


class VersionState(StrEnum):
    """Life of a dataset version. Only a ``READY`` version may be read."""

    PENDING = "pending"
    VALIDATING = "validating"
    READY = "ready"
    FAILED = "failed"


class FileState(StrEnum):
    """Condition of a file on disk compared with what the database says about it."""

    PRESENT = "present"
    MISSING = "missing"
    """Recorded, but absent or damaged."""

    ORPHANED = "orphaned"
    """On disk, but no version or raw object refers to it."""


class RunStatus(StrEnum):
    """Life of a run. The last four are final."""

    QUEUED = "queued"
    RUNNING = "running"
    WAITING = "waiting"
    """Paused until the provider allows more downloads. It continues by itself."""

    SUCCEEDED = "succeeded"
    INSUFFICIENT_DATA = "insufficient_data"
    FAILED = "failed"
    CANCELLED = "cancelled"


FINAL_RUN_STATUSES = frozenset(
    {RunStatus.SUCCEEDED, RunStatus.INSUFFICIENT_DATA, RunStatus.FAILED, RunStatus.CANCELLED}
)


class AttemptOutcome(StrEnum):
    """How one execution of a run ended."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SUPERSEDED = "superseded"
    """A later attempt took over, for example because this one stopped responding."""

    LOST = "lost"
    """The worker disappeared, for example because its process was killed."""

    INTERRUPTED = "interrupted"
    """The worker was shut down in an orderly way, or the provider's limit was used up."""

    CANCELLED = "cancelled"
