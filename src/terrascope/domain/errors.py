"""Exceptions shared by all layers.

The split that matters is transient versus permanent: the job queue retries the first
kind and must never retry the second.
"""


class TerraScopeError(Exception):
    """Base class for every error TerraScope raises on purpose."""


class SchemaError(TerraScopeError):
    """A table does not satisfy the canonical observation schema."""


class ProviderError(TerraScopeError):
    """A data provider could not deliver usable data."""


class TransientProviderError(ProviderError):
    """The request may succeed later, for example after a timeout or HTTP 503.

    Args:
        message: What happened.
        retry_after: Seconds the provider asked to wait, if it said so.
        status: The HTTP status, or None if there was no answer.
        explanation: What the provider wrote about it. Untrusted text.
    """

    def __init__(
        self,
        message: str,
        retry_after: float | None = None,
        *,
        status: int | None = None,
        explanation: str = "",
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.status = status
        self.explanation = explanation


class RunPausedError(TerraScopeError):
    """Nothing is wrong, and the run continues later.

    Args:
        message: What it waits for.
        seconds: How long to pause.
    """

    def __init__(self, message: str, seconds: float) -> None:
        super().__init__(message)
        self.seconds = seconds


class ProviderPausedError(RunPausedError, ProviderError):
    """The provider's limit is used up."""


class PermanentProviderError(ProviderError):
    """Repeating the same request cannot succeed, for example after HTTP 404."""


class ParseError(PermanentProviderError):
    """The provider delivered data that does not match its documented format."""


class StorageError(TerraScopeError):
    """Stored data or its metadata is not usable."""


class VersionUnavailableError(StorageError):
    """The dataset version does not exist, is not ready, or has a damaged file."""


class StaleAttemptError(StorageError):
    """This attempt no longer owns its run, so nothing it produced may be committed."""


class RunConflictError(StorageError):
    """The run cannot do what was asked, for example start again after it has ended."""


class NotFoundError(StorageError):
    """No record has the requested ID."""


class MissingDataError(StorageError):
    """An analysis needs data that has not been retrieved yet."""


class UnusableValueError(StorageError):
    """A value that the database cannot hold, such as text with a NUL character."""


class QueueFullError(StorageError):
    """Too many runs are already waiting."""


class RunCancelledError(TerraScopeError):
    """A person asked to stop this run."""


class WorkerStoppingError(TerraScopeError):
    """The worker is shutting down. The run is not at fault and should continue elsewhere."""
