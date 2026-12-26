"""Content hash of an observation table.

The hash identifies the data, not the file. Two Parquet files with the same observations can
differ in their bytes, for example after a library update, so file checksums cannot be used
to recognise data that is already stored.
"""

import hashlib

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from terrascope.domain.errors import SchemaError
from terrascope.domain.observations import OBSERVATION_SCHEMA, SCHEMA_VERSION

KEY = ["variable", "location_id", "interval_start"]
"""Identifies one observation, and is the order in which observations are stored."""


def sort_canonically(table: pa.Table) -> pa.Table:
    """Return the table in storage order.

    Raises:
        SchemaError: If the schema differs, the table is empty or an observation is repeated.
    """
    if not table.schema.equals(OBSERVATION_SCHEMA):
        raise SchemaError(f"not the canonical observation schema: {table.schema}")
    if table.num_rows == 0:
        raise SchemaError("the table contains no observations")
    if table.group_by(KEY).aggregate([]).num_rows != table.num_rows:
        raise SchemaError("the table contains the same observation more than once")
    return table.sort_by([(name, "ascending") for name in KEY]).combine_chunks()


def content_hash(table: pa.Table) -> str:
    """Hash a canonically sorted table together with its schema version.

    Every part is preceded by its length, so moving a character from one text value to the
    next changes the hash. Nulls are hashed as a separate mask, never as a value.
    """
    digest = hashlib.sha256()

    def add(part: bytes) -> None:
        digest.update(len(part).to_bytes(8, "little"))
        digest.update(part)

    add(SCHEMA_VERSION.encode())
    for field in OBSERVATION_SCHEMA:
        column = table.column(field.name)
        add(field.name.encode())
        add(np.asarray(column.is_null()).astype("u1").tobytes())
        if pa.types.is_string(field.type):
            text = column.fill_null("")
            add(np.asarray(pc.binary_length(text)).astype("<i8").tobytes())
            add("".join(text.to_pylist()).encode())
        elif pa.types.is_timestamp(field.type):
            add(np.asarray(column.cast(pa.int64())).astype("<i8").tobytes())
        else:
            # Adding zero turns -0.0 into 0.0. The two are equal, so they must hash alike.
            add((np.asarray(column.fill_null(0.0)) + 0.0).astype("<f8").tobytes())
    return digest.hexdigest()
