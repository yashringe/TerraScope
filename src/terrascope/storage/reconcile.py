"""Compare the database with the storage directory, and clean up after crashes."""

import shutil
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from uuid import UUID

import sqlalchemy as sa

from terrascope.domain.lifecycle import FileState, RunStatus, VersionState
from terrascope.storage.files import FileStore
from terrascope.storage.raw import RAW_LOCK
from terrascope.storage.schema import dataset_version, raw_object, run, stored_file
from terrascope.storage.versions import UNFINISHED, has_size, mark_failed


class Action(StrEnum):
    """What reconciliation did, or would do in a dry run."""

    CLOSE_VERSION = "close abandoned version"
    DELETE_LEFTOVER = "delete leftover file"
    REPORT_ORPHAN = "report orphaned file"
    DELETE_ORPHAN = "delete orphaned file"
    MARK_MISSING = "mark file missing"
    MARK_PRESENT = "mark file present again"
    REPORT_RAW_MISSING = "report missing raw object"


@dataclass(frozen=True, slots=True)
class Finding:
    """One difference between the database and the disk."""

    action: Action
    subject: str
    """A version ID, or a path relative to the storage directory."""


class Reconciler:
    """Repairs differences. It never touches a run that is active or a recent change.

    Args:
        engine: Database that holds the metadata.
        files: Directory tree to compare with it.
        grace: Changes younger than this are skipped, because work may still be going on.
        orphan_retention: How long an orphaned file is kept after it was first reported.
    """

    def __init__(
        self,
        engine: sa.Engine,
        files: FileStore,
        grace: timedelta = timedelta(hours=1),
        orphan_retention: timedelta = timedelta(days=7),
    ) -> None:
        self._engine = engine
        self._files = files
        self._grace = grace
        self._retention = orphan_retention

    def run(
        self,
        *,
        dry_run: bool = False,
        verify_checksums: bool = False,
        now: datetime | None = None,
    ) -> list[Finding]:
        """Run every check and return what was found. A dry run changes nothing."""
        now = now or datetime.now(UTC)
        return [
            *self._close_abandoned(now, dry_run),
            *self._check_unowned(now, dry_run),
            *self._check_recorded(now, dry_run, verify_checksums),
        ]

    def _close_abandoned(self, now: datetime, dry_run: bool) -> list[Finding]:
        """Close unfinished versions whose attempt can no longer commit them."""
        abandoned = (
            sa.select(dataset_version.c.id, dataset_version.c.run_id, dataset_version.c.dataset_id)
            .join(run, run.c.id == dataset_version.c.run_id)
            .where(dataset_version.c.state.in_(UNFINISHED))
            .where(dataset_version.c.updated_at < now - self._grace)
            .where(
                sa.or_(
                    run.c.status != RunStatus.RUNNING,
                    run.c.current_attempt != dataset_version.c.attempt,
                )
            )
        )
        with self._engine.connect() as connection:
            rows = connection.execute(abandoned).all()
        closed = []
        for row in rows:
            if not dry_run:
                # An attempt that lost its run can never own it again, so the condition
                # above stays true. The state is checked once more by mark_failed.
                with self._engine.begin() as connection:
                    if not mark_failed(connection, row.id, "abandoned by its worker"):
                        continue
                self._files.discard(row.dataset_id, row.id)
            closed.append(Finding(Action.CLOSE_VERSION, str(row.id)))
        return closed

    def _check_unowned(self, now: datetime, dry_run: bool) -> list[Finding]:
        """Handle files that no ready version, active version or raw object owns."""
        with self._engine.connect() as connection:
            states: dict[UUID, str] = dict(
                connection.execute(sa.select(dataset_version.c.id, dataset_version.c.state)).all()
            )
            raw = set(connection.execute(sa.select(raw_object.c.sha256)).scalars())
            known = dict(
                connection.execute(
                    sa.select(stored_file.c.path, stored_file.c.state_since).where(
                        stored_file.c.state == FileState.ORPHANED
                    )
                ).all()
            )
        findings, orphans = [], set()
        for path in self._files.walk():
            subject = self._files.relative(path)
            in_raw = path.is_relative_to(self._files.raw)
            version_id = None if in_raw else _version_of(path)
            if in_raw and path.name in raw:
                continue
            state = states.get(version_id) if version_id else None
            if state in (VersionState.READY, *UNFINISHED):
                continue
            if _modified(path) > now - self._grace:
                continue

            if state == VersionState.FAILED:
                findings.append(Finding(Action.DELETE_LEFTOVER, subject))
                if not dry_run:
                    _delete(path)
                continue
            orphans.add(subject)
            if subject not in known:
                findings.append(Finding(Action.REPORT_ORPHAN, subject))
                if not dry_run:
                    self._record_orphan(subject, path.stat().st_size, now)
            elif known[subject] < now - self._retention:
                findings.append(Finding(Action.DELETE_ORPHAN, subject))
                if not dry_run:
                    self._delete_orphan(subject, path, in_raw=in_raw)
        if not dry_run:
            self._forget_orphans(known.keys() - orphans)
        return findings

    def _check_recorded(
        self, now: datetime, dry_run: bool, verify_checksums: bool
    ) -> list[Finding]:
        """Check that every recorded file exists and is intact."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                sa.select(stored_file).where(stored_file.c.version_id.is_not(None))
            ).all()
            raw = connection.execute(
                sa.select(raw_object).where(raw_object.c.created_at < now - self._grace)
            ).all()
        findings = []
        for row in rows:
            path = self._files.root / row.path
            intact = has_size(path, row.size_bytes)
            # A file that was missing must prove its content before it is trusted again.
            if intact and (verify_checksums or row.state == FileState.MISSING):
                intact = self._files.facts(path).sha256 == row.sha256
            state = FileState.PRESENT if intact else FileState.MISSING
            if state == row.state:
                continue
            action = Action.MARK_PRESENT if intact else Action.MARK_MISSING
            findings.append(Finding(action, row.path))
            if not dry_run:
                with self._engine.begin() as connection:
                    connection.execute(
                        sa.update(stored_file)
                        .where(stored_file.c.path == row.path)
                        .where(stored_file.c.sha256 == row.sha256)
                        .values(state=state, state_since=now)
                    )
        for row in raw:
            path = self._files.raw_path(row.sha256)
            intact = has_size(path, row.size_bytes)
            if intact and verify_checksums:
                intact = self._files.facts(path).sha256 == row.sha256
            if not intact:
                findings.append(Finding(Action.REPORT_RAW_MISSING, self._files.relative(path)))
        return findings

    def _record_orphan(self, subject: str, size_bytes: int, now: datetime) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                sa.insert(stored_file).values(
                    path=subject, state=FileState.ORPHANED, size_bytes=size_bytes, state_since=now
                )
            )

    def _delete_orphan(self, subject: str, path: Path, *, in_raw: bool) -> None:
        with self._engine.begin() as connection:
            if in_raw:
                # A download of the same bytes may have registered this object just now.
                connection.execute(sa.select(sa.func.pg_advisory_xact_lock(RAW_LOCK)))
                owned = sa.select(sa.exists().where(raw_object.c.sha256 == path.name))
                if connection.execute(owned).scalar_one():
                    return
            _delete(path)
            connection.execute(sa.delete(stored_file).where(stored_file.c.path == subject))

    def _forget_orphans(self, subjects: set[str]) -> None:
        """Drop reports about files that have disappeared or found their owner."""
        with self._engine.begin() as connection:
            connection.execute(
                sa.delete(stored_file).where(
                    stored_file.c.path.in_(subjects), stored_file.c.state == FileState.ORPHANED
                )
            )


def _version_of(path: Path) -> UUID | None:
    """Return the version a file belongs to according to its directory name."""
    try:
        return UUID(path.parent.name)
    except ValueError:
        return None


def _modified(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC)


def _delete(path: Path) -> None:
    path.unlink(missing_ok=True)
    if _version_of(path) is not None and not any(path.parent.iterdir()):
        shutil.rmtree(path.parent)
