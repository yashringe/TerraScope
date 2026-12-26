"""Content hash and file store. No database needed."""

import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from terrascope.domain.errors import SchemaError, StorageError
from terrascope.domain.observations import to_observation_table
from terrascope.storage.content import content_hash, sort_canonically
from terrascope.storage.files import FileStore


def make_table(**changes: object) -> pa.Table:
    start = pd.to_datetime(["2020-01-01", "2020-01-02", "2020-01-03"], utc=True)
    columns: dict[str, object] = {
        "location_id": ["a", "a", "a"],
        "variable": "precipitation_sum",
        "interval_start": start,
        "interval_end": start + pd.Timedelta(days=1),
        "value": [0.0, 1.5, None],
        "quality": ["unchecked", "unchecked", "missing"],
        "source_flag": ["10", None, ""],
    }
    return to_observation_table(pd.DataFrame(columns | changes))


def hash_of(table: pa.Table) -> str:
    return content_hash(sort_canonically(table))


def test_the_hash_is_fixed() -> None:
    """A change here means every stored hash is invalid. Raise SCHEMA_VERSION instead."""
    assert hash_of(make_table()) == (
        "dab730f61e07c26b7f0529a46d9085a3639df9172e58b9652f1b08845d06141b"
    )


def test_the_hash_ignores_order_chunks_file_format_and_the_sign_of_zero(tmp_path: Path) -> None:
    table = make_table()
    expected = hash_of(table)
    assert hash_of(table.take(pa.array([2, 0, 1]))) == expected
    assert hash_of(pa.concat_tables([table.slice(0, 1), table.slice(1)])) == expected
    assert hash_of(make_table(value=[-0.0, 1.5, None])) == expected
    pq.write_table(table, tmp_path / "x.parquet", compression="none", row_group_size=1)
    assert hash_of(pq.read_table(tmp_path / "x.parquet")) == expected


@pytest.mark.parametrize(
    "changes",
    [
        {"value": [0.0, 1.5000000000000002, None]},
        {"value": [0.0, None, None], "quality": ["unchecked", "missing", "missing"]},
        {"source_flag": ["1", "0", ""]},
        {"source_flag": ["10", "", ""]},
        {"source_flag": ["10", None, None]},
        {"location_id": ["b", "b", "b"]},
        {"quality": ["ok", "unchecked", "missing"]},
    ],
)
def test_the_hash_notices_every_change(changes: dict[str, object]) -> None:
    assert hash_of(make_table(**changes)) != hash_of(make_table())


def test_duplicates_are_refused() -> None:
    table = make_table()
    with pytest.raises(SchemaError, match="more than once"):
        sort_canonically(pa.concat_tables([table, table]))


@pytest.mark.parametrize("dataset_id", ["../x", "a/b", "A", "", "a--b", "a\n", ".."])
def test_a_dataset_id_cannot_leave_the_storage_directory(dataset_id: str, tmp_path: Path) -> None:
    with pytest.raises(StorageError):
        FileStore(tmp_path).published_dir(dataset_id, uuid4())


def test_a_raw_path_accepts_only_a_hash(tmp_path: Path) -> None:
    with pytest.raises(StorageError):
        FileStore(tmp_path).raw_path("../../etc/passwd")


def test_publishing_never_overwrites(tmp_path: Path) -> None:
    files = FileStore(tmp_path)
    version_id = uuid4()
    files.stage(version_id, make_table())
    files.publish("data", version_id)
    files.stage(version_id, make_table())
    with pytest.raises(StorageError, match="already exists"):
        files.publish("data", version_id)


def test_a_damaged_raw_object_is_replaced(tmp_path: Path) -> None:
    files = FileStore(tmp_path)
    sha256 = files.put_raw(b"content")
    old = datetime(2020, 1, 1, tzinfo=UTC).timestamp()
    os.utime(files.raw_path(sha256), (old, old))
    files.put_raw(b"content")
    assert files.raw_path(sha256).stat().st_mtime == old  # an intact copy is not rewritten

    files.raw_path(sha256).write_bytes(b"broken")
    assert files.get_raw(sha256) is None
    files.put_raw(b"content")
    assert files.get_raw(sha256) == b"content"
