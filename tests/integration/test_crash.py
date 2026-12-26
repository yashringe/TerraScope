"""Kill a real process after each publishing step."""

import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import sqlalchemy as sa

from terrascope.domain.errors import VersionUnavailableError
from terrascope.domain.lifecycle import RunStatus, VersionState
from terrascope.storage.files import FileStore
from terrascope.storage.reconcile import Reconciler
from terrascope.storage.schema import dataset_version, run
from terrascope.storage.versions import Step, VersionStore
from tests.integration import crashing_worker
from tests.integration.conftest import DATASET, new_attempt


@pytest.mark.parametrize(
    ("step", "left_behind"),
    [
        (Step.DECLARE, VersionState.PENDING),
        (Step.STAGE, VersionState.PENDING),
        (Step.VALIDATE, VersionState.VALIDATING),
        (Step.PUBLISH, VersionState.VALIDATING),
        (Step.COMMIT, VersionState.READY),
    ],
)
def test_a_killed_worker_never_leaves_a_partial_version(
    step: Step,
    left_behind: VersionState,
    engine: sa.Engine,
    database_url: str,
    files: FileStore,
    table: pa.Table,
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.parquet"
    pq.write_table(table, source)
    attempt = new_attempt(engine)

    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            crashing_worker.__file__,
            database_url,
            str(files.root),
            str(source),
            str(attempt.run_id),
            str(attempt.number),
            step,
        ],
        check=False,
    )
    assert result.returncode == crashing_worker.EXIT_CODE

    with engine.connect() as connection:
        crashed = connection.execute(sa.select(dataset_version)).one()
        status = connection.execute(sa.select(run.c.status)).scalar_one()
    assert crashed.state == left_behind
    store = VersionStore(engine, files)
    if step == Step.COMMIT:
        assert status == RunStatus.SUCCEEDED
        assert store.read(crashed.id).num_rows == table.num_rows
        assert Reconciler(engine, files).run(verify_checksums=True) == []
        return
    with pytest.raises(VersionUnavailableError):
        store.read(crashed.id)

    # The next attempt succeeds, and clean-up removes the leftovers but not its result.
    publication = store.publish(new_attempt(engine, attempt.run_id), DATASET, table, {})
    assert publication.created
    Reconciler(engine, files).run(now=datetime.now(UTC) + timedelta(hours=2))
    with engine.connect() as connection:
        states = dict(
            connection.execute(sa.select(dataset_version.c.id, dataset_version.c.state)).all()
        )
    assert states == {crashed.id: VersionState.FAILED, publication.version_id: VersionState.READY}
    remaining = [files.relative(path) for path in files.walk()]
    assert remaining == [f"curated/{DATASET}/{publication.version_id}/part-0000.parquet"]
    assert store.read(publication.version_id).num_rows == table.num_rows
