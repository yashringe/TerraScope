import threading
from concurrent.futures import ThreadPoolExecutor

import pyarrow as pa
import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext

from terrascope.domain.errors import (
    RunConflictError,
    SchemaError,
    StaleAttemptError,
    VersionUnavailableError,
)
from terrascope.domain.lifecycle import AttemptOutcome, RunStatus, VersionState
from terrascope.storage import runs
from terrascope.storage.content import content_hash, sort_canonically
from terrascope.storage.files import FileStore
from terrascope.storage.schema import dataset_version, metadata, run, run_attempt, stored_file
from terrascope.storage.versions import Step, VersionStore
from tests.integration.conftest import DATASET, new_attempt


def scalars(engine: sa.Engine, column: sa.Column[object]) -> list[object]:
    with engine.connect() as connection:
        return list(connection.execute(sa.select(column)).scalars())


def test_migrations_create_exactly_the_declared_schema(engine: sa.Engine) -> None:
    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection,
            opts={"include_name": lambda name, kind, _: kind != "table" or name in metadata.tables},
        )
        assert compare_metadata(context, metadata) == []


def test_a_published_version_returns_the_same_observations(
    engine: sa.Engine, files: FileStore, table: pa.Table
) -> None:
    store = VersionStore(engine, files)
    attempt = new_attempt(engine)
    publication = store.publish(attempt, DATASET, table, {"note": 1})

    stored = store.read(publication.version_id)
    assert stored.equals(sort_canonically(table))
    with engine.connect() as connection:
        row = connection.execute(sa.select(dataset_version)).one()
        finished = connection.execute(sa.select(run)).one()
    assert row.content_hash == content_hash(stored)
    assert row.row_count == table.num_rows
    assert row.summary == {"note": 1}
    assert finished.status == RunStatus.SUCCEEDED
    assert finished.output_version_id == publication.version_id


def test_repeated_content_creates_no_second_version(
    engine: sa.Engine, files: FileStore, table: pa.Table
) -> None:
    store = VersionStore(engine, files)
    first = store.publish(new_attempt(engine), DATASET, table, {})
    shuffled = table.take(pa.array(range(table.num_rows - 1, -1, -1)))
    second = store.publish(new_attempt(engine), DATASET, shuffled, {})

    assert not second.created
    assert second.version_id == first.version_id
    assert scalars(engine, run.c.output_version_id) == [first.version_id] * 2
    assert len(list(files.walk())) == 1


def test_simultaneous_ingestions_agree_on_one_version(
    engine: sa.Engine, files: FileStore, table: pa.Table
) -> None:
    barrier = threading.Barrier(2, timeout=20)

    def meet_before_commit(step: Step) -> None:
        if step == Step.PUBLISH:
            barrier.wait()

    def publish(attempt: runs.Attempt) -> object:
        store = VersionStore(engine, files, after_step=meet_before_commit)
        return store.publish(attempt, DATASET, table, {}).version_id

    with ThreadPoolExecutor(2) as pool:
        ids = list(pool.map(publish, [new_attempt(engine), new_attempt(engine)]))
    assert ids[0] == ids[1]
    assert len(list(files.walk())) == 1


@pytest.mark.parametrize("step", [Step.DECLARE, Step.STAGE, Step.VALIDATE, Step.PUBLISH])
def test_a_late_worker_cannot_commit(
    step: Step, engine: sa.Engine, files: FileStore, table: pa.Table
) -> None:
    """The worker freezes after a step, and another attempt takes over before it wakes."""
    attempt = new_attempt(engine)

    def lose_the_run(current: Step) -> None:
        if current == step:
            new_attempt(engine, attempt.run_id)

    with pytest.raises(StaleAttemptError):
        VersionStore(engine, files, after_step=lose_the_run).publish(attempt, DATASET, table, {})
    assert scalars(engine, dataset_version.c.state) == [VersionState.FAILED]
    assert scalars(engine, run.c.status) == [RunStatus.RUNNING]
    assert list(files.walk()) == []


def test_invalid_tables_are_not_published(
    engine: sa.Engine, files: FileStore, table: pa.Table
) -> None:
    store = VersionStore(engine, files)
    attempt = new_attempt(engine)
    for bad in (table.slice(0, 0), pa.concat_tables([table, table]), table.drop(["value"])):
        with pytest.raises(SchemaError):
            store.publish(attempt, DATASET, bad, {})
    assert scalars(engine, dataset_version.c.state) == [VersionState.FAILED] * 3
    assert list(files.walk()) == []


def test_a_damaged_file_blocks_reading_and_is_repaired_by_the_next_ingestion(
    engine: sa.Engine, files: FileStore, table: pa.Table
) -> None:
    store = VersionStore(engine, files)
    first = store.publish(new_attempt(engine), DATASET, table, {})
    path = files.root / str(scalars(engine, stored_file.c.path)[0])
    path.write_bytes(b"damaged")
    with pytest.raises(VersionUnavailableError):
        store.read(first.version_id)

    second = store.publish(new_attempt(engine), DATASET, table, {})
    assert second.version_id == first.version_id
    assert store.read(first.version_id).equals(sort_canonically(table))


def test_a_repeated_idempotency_key_returns_the_original_run(engine: sa.Engine) -> None:
    with engine.begin() as connection:
        first, created = runs.create_run(connection, "ingestion", {"a": 1}, "key")
        assert created
        assert runs.create_run(connection, "ingestion", {"a": 1}, "key") == (first, False)
        with pytest.raises(RunConflictError, match="another request"):
            runs.create_run(connection, "ingestion", {"a": 2}, "key")


def test_a_finished_run_cannot_start_again(
    engine: sa.Engine, files: FileStore, table: pa.Table
) -> None:
    attempt = new_attempt(engine)
    VersionStore(engine, files).publish(attempt, DATASET, table, {})
    with pytest.raises(RunConflictError, match="already ended"):
        new_attempt(engine, attempt.run_id)
    assert scalars(engine, run_attempt.c.outcome) == [AttemptOutcome.SUCCEEDED]
