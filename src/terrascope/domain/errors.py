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
    """The request may succeed later, for example after a timeout or HTTP 503."""


class PermanentProviderError(ProviderError):
    """Repeating the same request cannot succeed, for example after HTTP 404."""


class ParseError(PermanentProviderError):
    """The provider delivered data that does not match its documented format."""
