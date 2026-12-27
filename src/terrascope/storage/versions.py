"""Publishing and reading immutable dataset versions.

PostgreSQL and the file system cannot share a transaction. The order of the steps makes that
safe: the database row comes first, the files second, and readers accept a version only when
its row says ``READY``. Stopping at any point therefore leaves leftovers, never a half-visible
version. ``reconcile`` removes the leftovers.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import sqlalchemy as sa

from terrascope.domain.errors import StorageError, VersionUnavailableError
from terrascope.domain.lifecycle import FileState, VersionState
from terrascope.domain.observations import SCHEMA_VERSION
from terrascope.storage import runs
from terrascope.storage.content import content_hash, sort_canonically
from terrascope.storage.files import FileFacts, FileStore
from terrascope.storage.runs import Attempt
from terrascope.storage.schema import dataset, dataset_version, stored_file

logger = logging.getLogger(__name__)

UNFINISHED = (VersionState.PENDING, VersionState.VALIDATING)


class Step(StrEnum):
    """The five publishing steps, in order."""

    DECLARE = "declare"
    STAGE = "stage"
    VALIDATE = "validate"
    PUBLISH = "publish"
    COMMIT = "commit"


@dataclass(frozen=True, slots=True)
class Publication:
    """Result of publishing."""

    version_id: UUID
    created: bool
    """False if a version with the same content already existed and is used instead."""


def _do_nothing(step: Step) -> None:
    pass


class VersionStore:
    """Publishes and reads dataset versions.

    Args:
        engine: Database that holds the metadata.
        files: Directory tree that holds the observations.
        after_step: Called after each step. Tests use it to stop the process there.
    """

    def __init__(
        self,
        engine: sa.Engine,
        files: FileStore,
        after_step: Callable[[Step], None] = _do_nothing,
    ) -> None:
        self._engine = engine
        self._files = files
        self._after_step = after_step

    def publish(
        self, attempt: Attempt, dataset_id: str, table: pa.Table, summary: dict[str, Any]
    ) -> Publication:
        """Store a table as a new version and end the run successfully.

        Raises:
            StaleAttemptError: If another attempt took over. Nothing becomes visible.
            SchemaError: If the table is empty, has duplicates or a different schema.
        """
        version_id = uuid4()
        self._declare(version_id, attempt, dataset_id, summary)
        try:
            self._after_step(Step.DECLARE)
            staged = self._files.stage(version_id, sort_canonically(table))
            self._after_step(Step.STAGE)
            content = self._validate(version_id, attempt, staged)
            self._after_step(Step.VALIDATE)
            path = self._files.publish(dataset_id, version_id)
            self._after_step(Step.PUBLISH)
            publication = self._commit(version_id, attempt, dataset_id, path, content)
        except Exception as error:
            self._abandon(version_id, dataset_id, error)
            raise
        if not publication.created:
            self._discard_duplicate(dataset_id, version_id)
        self._after_step(Step.COMMIT)
        return publication

    def read(self, version_id: UUID) -> pa.Table:
        """Load the observations of a ready version.

        Raises:
            VersionUnavailableError: If the version is not ready or its file is damaged.
        """
        with self._engine.connect() as connection:
            rows = connection.execute(
                sa.select(stored_file.c.path, stored_file.c.state, stored_file.c.size_bytes)
                .join(dataset_version)
                .where(dataset_version.c.id == version_id)
                .where(dataset_version.c.state == VersionState.READY)
            ).all()
        if not rows:
            raise VersionUnavailableError(f"version {version_id} is not ready")
        tables = []
        for row in rows:
            path = self._files.root / row.path
            if row.state != FileState.PRESENT or not has_size(path, row.size_bytes):
                raise VersionUnavailableError(f"{row.path} is missing or damaged")
            tables.append(pq.read_table(path, partitioning=None))
        return pa.concat_tables(tables)

    def summary(self, version_id: UUID) -> dict[str, Any]:
        """Return the facts that were stored with a version."""
        with self._engine.connect() as connection:
            summary: dict[str, Any] = connection.execute(
                sa.select(dataset_version.c.summary).where(dataset_version.c.id == version_id)
            ).scalar_one()
        return summary

    def _declare(
        self, version_id: UUID, attempt: Attempt, dataset_id: str, summary: dict[str, Any]
    ) -> None:
        with self._engine.begin() as connection:
            runs.require_current(connection, attempt)
            connection.execute(
                sa.insert(dataset_version).values(
                    id=version_id,
                    dataset_id=dataset_id,
                    run_id=attempt.run_id,
                    attempt=attempt.number,
                    state=VersionState.PENDING,
                    schema_version=SCHEMA_VERSION,
                    summary=summary,
                )
            )

    def _validate(self, version_id: UUID, attempt: Attempt, staged: Path) -> dict[str, Any]:
        """Check the file as written, not the table in memory."""
        with self._engine.begin() as connection:
            runs.require_current(connection, attempt)
            self._update(connection, version_id, state=VersionState.VALIDATING)
        table = sort_canonically(pq.read_table(staged, partitioning=None))
        return {
            "content_hash": content_hash(table),
            "row_count": table.num_rows,
            "first_interval_start": pc.min(table["interval_start"]).as_py(),
            "last_interval_end": pc.max(table["interval_end"]).as_py(),
        }

    def _commit(
        self,
        version_id: UUID,
        attempt: Attempt,
        dataset_id: str,
        path: Path,
        content: dict[str, Any],
    ) -> Publication:
        facts = self._files.facts(path)
        with self._engine.begin() as connection:
            runs.require_current(connection, attempt)
            # Locking the dataset lets only one version of it become ready at a time.
            connection.execute(
                sa.select(dataset.c.id).where(dataset.c.id == dataset_id).with_for_update()
            )
            existing: UUID | None = connection.execute(
                sa.select(dataset_version.c.id).where(
                    dataset_version.c.dataset_id == dataset_id,
                    dataset_version.c.content_hash == content["content_hash"],
                    dataset_version.c.state == VersionState.READY,
                )
            ).scalar_one_or_none()
            if existing is None:
                self._update(connection, version_id, state=VersionState.READY, **content)
                self._record_file(connection, version_id, path, facts)
            else:
                self._repair_if_damaged(connection, dataset_id, existing, version_id, facts)
                self._update(
                    connection,
                    version_id,
                    state=VersionState.FAILED,
                    failure_reason=f"same content as version {existing}",
                )
            runs.succeed(connection, attempt, existing or version_id)
        return Publication(existing or version_id, created=existing is None)

    def _repair_if_damaged(
        self,
        connection: sa.Connection,
        dataset_id: str,
        existing: UUID,
        replacement: UUID,
        facts: FileFacts,
    ) -> None:
        """Without this, the only good copy would be thrown away as a duplicate."""
        recorded = connection.execute(
            sa.select(stored_file).where(stored_file.c.version_id == existing)
        ).one()
        path = self._files.root / recorded.path
        if recorded.state == FileState.PRESENT and has_size(path, recorded.size_bytes):
            return
        restored = self._files.restore(dataset_id, existing, replacement)
        connection.execute(sa.delete(stored_file).where(stored_file.c.version_id == existing))
        self._record_file(connection, existing, restored, facts)

    def _record_file(
        self, connection: sa.Connection, version_id: UUID, path: Path, facts: FileFacts
    ) -> None:
        connection.execute(
            sa.insert(stored_file).values(
                path=self._files.relative(path),
                version_id=version_id,
                state=FileState.PRESENT,
                size_bytes=facts.size_bytes,
                sha256=facts.sha256,
            )
        )

    def _discard_duplicate(self, dataset_id: str, version_id: UUID) -> None:
        """The run has already succeeded, so a file that is still in use must not fail it."""
        try:
            self._files.discard(dataset_id, version_id)
        except OSError:
            logger.exception("could not delete the duplicate version %s", version_id)

    def _abandon(self, version_id: UUID, dataset_id: str, error: Exception) -> None:
        """Clean up after an error. Whatever fails here is left to reconciliation."""
        try:
            with self._engine.begin() as connection:
                failed = mark_failed(connection, version_id, f"{type(error).__name__}: {error}")
            # A lost connection can hide a commit that succeeded. Then the row is READY,
            # nothing was marked, and the files must stay.
            if failed:
                self._files.discard(dataset_id, version_id)
        except (sa.exc.SQLAlchemyError, OSError, StorageError):
            logger.exception("could not clean up version %s", version_id)

    @staticmethod
    def _update(connection: sa.Connection, version_id: UUID, **values: Any) -> None:
        """Change a version that is still unfinished. A closed version never changes."""
        changed = connection.execute(
            sa.update(dataset_version)
            .where(dataset_version.c.id == version_id, dataset_version.c.state.in_(UNFINISHED))
            .values(updated_at=sa.func.now(), **values)
        ).rowcount
        if changed != 1:
            raise StorageError(f"version {version_id} is already closed")


def mark_failed(connection: sa.Connection, version_id: UUID, reason: str) -> bool:
    """Close an unfinished version. Returns False if it was already closed."""
    changed = connection.execute(
        sa.update(dataset_version)
        .where(dataset_version.c.id == version_id, dataset_version.c.state.in_(UNFINISHED))
        .values(state=VersionState.FAILED, failure_reason=reason, updated_at=sa.func.now())
    ).rowcount
    return changed == 1


def has_size(path: Path, size_bytes: int) -> bool:
    """Whether a file exists with exactly this size."""
    return path.is_file() and path.stat().st_size == size_bytes
