"""Downloading through the store of raw files, within the limits of the provider."""

import time
from collections.abc import Callable
from urllib.parse import urlsplit
from uuid import UUID

import sqlalchemy as sa

from terrascope.domain.errors import (
    ProviderError,
    ProviderPausedError,
    TransientProviderError,
)
from terrascope.providers.base import Chunk, Provider, RawObject
from terrascope.services.execution import Checkpoint
from terrascope.storage import calls
from terrascope.storage.files import FileStore
from terrascope.storage.raw import RawStore

LONGEST_WAIT = 65.0
"""A longer pause ends the attempt, so the worker is free for other runs."""


class Downloader:
    """Returns the content of planned downloads, from the store if possible.

    Args:
        engine: Database with the record of all downloads.
        files: Directory tree with the raw files.
        sleep: Replaceable for tests.
    """

    def __init__(
        self, engine: sa.Engine, files: FileStore, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        self._engine = engine
        self._raw = RawStore(engine, files)
        self._sleep = sleep

    def get(
        self, run_id: UUID, provider: Provider, chunk: Chunk, checkpoint: Checkpoint
    ) -> RawObject:
        """Return one file, and record that the run used it.

        Raises:
            ProviderPausedError: If a limit is used up for longer than a minute.
        """
        stored = self._raw.load(run_id, chunk.url)
        if stored is None and chunk.is_final:
            stored = self._raw.load_from_any_run(chunk.url)
        if stored is not None:
            raw = RawObject(chunk, *stored)
        else:
            raw = self._download(provider, chunk, checkpoint)
        self._raw.save(run_id, chunk.url, chunk.role, raw.content, raw.sha256, raw.retrieved_at)
        return raw

    def _download(self, provider: Provider, chunk: Chunk, checkpoint: Checkpoint) -> RawObject:
        host = urlsplit(chunk.url).hostname or ""
        limits = [(limit.seconds, limit.cost) for limit in provider.limits()]
        while True:
            checkpoint()
            call_id, wait = calls.reserve(self._engine, host, chunk.cost, limits)
            if call_id is not None:
                break
            if wait > LONGEST_WAIT:
                raise ProviderPausedError(f"the limit for {host} is used up", wait)
            # Short steps, so that cancelling and shutting down do not have to wait.
            self._sleep(min(wait, 5.0))

        started = time.monotonic()
        try:
            raw = provider.fetch(chunk)
        except ProviderError as error:
            calls.finish(self._engine, call_id, _classify(error), time.monotonic() - started, 0)
            raise
        seconds = time.monotonic() - started
        calls.finish(self._engine, call_id, "ok", seconds, len(raw.content))
        return raw


def _classify(error: ProviderError) -> str:
    """Return a short name for metrics, never the text of the error."""
    if isinstance(error, ProviderPausedError):
        return "limit"
    if isinstance(error, TransientProviderError):
        return f"http_{error.status // 100}xx" if error.status else "no_answer"
    return "rejected"
