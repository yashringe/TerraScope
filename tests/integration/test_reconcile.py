from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pyarrow as pa
import pytest
import sqlalchemy as sa

from terrascope.domain.errors import VersionUnavailableError
from terrascope.domain.lifecycle import FileState
from terrascope.storage.files import FileStore
from terrascope.storage.raw import RawStore
from terrascope.storage.reconcile import Action, Finding, Reconciler
from terrascope.storage.schema import stored_file
from terrascope.storage.versions import VersionStore
from tests.integration.conftest import DATASET, new_attempt

LATER = timedelta(hours=2)


def file_states(engine: sa.Engine) -> list[str]:
    with engine.connect() as connection:
        return list(connection.execute(sa.select(stored_file.c.state)).scalars())


def test_an_active_run_is_left_alone(engine: sa.Engine, files: FileStore, table: pa.Table) -> None:
    store = VersionStore(engine, files)
    attempt = new_attempt(engine)
    findings: list[Finding] = []
    reconciler = Reconciler(engine, files)
    store._after_step = lambda _: findings.extend(reconciler.run(now=datetime.now(UTC) + LATER))
    assert store.publish(attempt, DATASET, table, {}).created
    assert findings == []


def test_orphans_are_reported_first_and_deleted_after_the_retention_time(
    engine: sa.Engine, files: FileStore, table: pa.Table
) -> None:
    """Restoring an old database backup leaves files that no row mentions."""
    path = files.stage(uuid4(), table)
    raw = files.raw_path(files.put_raw(b"unknown"))
    subjects = {files.relative(path), files.relative(raw)}
    reconciler = Reconciler(engine, files)
    now = datetime.now(UTC)

    assert reconciler.run(now=now) == []  # too recent
    assert {f.subject for f in reconciler.run(now=now + LATER, dry_run=True)} == subjects
    assert file_states(engine) == []
    found = reconciler.run(now=now + LATER)
    assert {f.subject for f in found} == subjects
    assert {f.action for f in found} == {Action.REPORT_ORPHAN}
    assert reconciler.run(now=now + timedelta(days=6)) == []
    assert path.exists()
    found = reconciler.run(now=now + timedelta(days=8))
    assert {f.action for f in found} == {Action.DELETE_ORPHAN}
    assert list(files.walk()) == []
    assert file_states(engine) == []


def test_a_lost_file_blocks_reading_until_it_returns(
    engine: sa.Engine, files: FileStore, table: pa.Table
) -> None:
    store = VersionStore(engine, files)
    version_id = store.publish(new_attempt(engine), DATASET, table, {}).version_id
    path = next(files.walk())
    content = path.read_bytes()
    reconciler = Reconciler(engine, files)

    path.unlink()
    assert [f.action for f in reconciler.run()] == [Action.MARK_MISSING]
    path.write_bytes(b"\0" * len(content))
    assert reconciler.run() == []  # same size, but not the same content
    with pytest.raises(VersionUnavailableError):
        store.read(version_id)

    path.write_bytes(content)
    assert [f.action for f in reconciler.run()] == [Action.MARK_PRESENT]
    assert store.read(version_id).num_rows == table.num_rows


def test_only_the_checksum_pass_finds_silent_damage(
    engine: sa.Engine, files: FileStore, table: pa.Table
) -> None:
    VersionStore(engine, files).publish(new_attempt(engine), DATASET, table, {})
    path = next(files.walk())
    content = bytearray(path.read_bytes())
    content[100] ^= 1
    path.write_bytes(content)
    reconciler = Reconciler(engine, files)
    assert reconciler.run() == []
    assert [f.action for f in reconciler.run(verify_checksums=True)] == [Action.MARK_MISSING]
    assert file_states(engine) == [FileState.MISSING]


def test_a_missing_raw_object_is_reported_and_not_reused(
    engine: sa.Engine, files: FileStore
) -> None:
    run_id = new_attempt(engine).run_id
    raw = RawStore(engine, files)
    sha256 = files.put_raw(b"raw")
    raw.save(run_id, "https://example.invalid/a", "all", b"raw", sha256, datetime.now(UTC))
    assert raw.load(run_id, "https://example.invalid/a") is not None
    now = datetime.now(UTC) + LATER
    assert Reconciler(engine, files).run(now=now, verify_checksums=True) == []

    files.raw_path(sha256).unlink()
    assert raw.load(run_id, "https://example.invalid/a") is None
    found = Reconciler(engine, files).run(now=now)
    assert [f.action for f in found] == [Action.REPORT_RAW_MISSING]


def test_undeletable_duplicates_do_not_fail_the_run_and_are_removed_later(
    engine: sa.Engine, files: FileStore, table: pa.Table, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows, for example, a virus scanner can hold a new file open."""
    store = VersionStore(engine, files)
    first = store.publish(new_attempt(engine), DATASET, table, {})

    def refuse(_dataset_id: str, _version_id: UUID) -> None:
        raise PermissionError("file is in use")

    with monkeypatch.context() as patch:
        patch.setattr(files, "discard", refuse)
        second = store.publish(new_attempt(engine), DATASET, table, {})
    assert second.version_id == first.version_id
    assert len(list(files.walk())) == 2

    found = Reconciler(engine, files).run(now=datetime.now(UTC) + LATER)
    assert [f.action for f in found] == [Action.DELETE_LEFTOVER]
    assert str(first.version_id) in next(files.walk()).as_posix()
