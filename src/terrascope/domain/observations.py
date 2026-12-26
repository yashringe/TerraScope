"""The canonical observation table that every provider must produce."""

from enum import StrEnum

import numpy as np
import pandas as pd
import pyarrow as pa

from terrascope.domain.errors import SchemaError
from terrascope.domain.variables import VARIABLES

SCHEMA_VERSION = "1.0"


class Quality(StrEnum):
    """Quality of one value as judged by TerraScope. The source's own flag is kept beside it."""

    OK = "ok"
    MISSING = "missing"
    SUSPECT = "suspect"
    REJECTED = "rejected"
    UNCHECKED = "unchecked"


OBSERVATION_SCHEMA = pa.schema(
    [
        pa.field("location_id", pa.string(), nullable=False),
        pa.field("variable", pa.string(), nullable=False),
        pa.field("interval_start", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("interval_end", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("value", pa.float64(), nullable=True),
        pa.field("quality", pa.string(), nullable=False),
        pa.field("source_flag", pa.string(), nullable=True),
    ],
    metadata={"terrascope.schema_version": SCHEMA_VERSION},
)


def to_observation_table(frame: pd.DataFrame) -> pa.Table:
    """Validate a DataFrame and convert it to the canonical Arrow table.

    Rows are never dropped or repaired. Physically implausible values and duplicates are
    data-quality findings for a later step, not schema errors.

    Raises:
        SchemaError: If a column is missing, unexpected, of the wrong type or inconsistent.
    """
    expected = OBSERVATION_SCHEMA.names
    if set(frame.columns) != set(expected):
        missing = sorted(set(expected) - set(frame.columns))
        extra = sorted(set(frame.columns) - set(expected))
        raise SchemaError(f"wrong columns: missing {missing}, unexpected {extra}")

    for column in ("interval_start", "interval_end"):
        dtype = frame[column].dtype
        if not isinstance(dtype, pd.DatetimeTZDtype) or str(dtype.tz) != "UTC":
            raise SchemaError(f"{column} must be a UTC timestamp, got {dtype}")

    required = [field.name for field in OBSERVATION_SCHEMA if not field.nullable]
    with_nulls = [name for name in required if frame[name].isna().any()]
    if with_nulls:
        raise SchemaError(f"null values in required columns {with_nulls}")

    if not (frame["interval_start"] < frame["interval_end"]).all():
        raise SchemaError("every interval must end after it starts")
    if unknown := set(frame["variable"]) - VARIABLES.keys():
        raise SchemaError(f"unknown variables {sorted(unknown)}")
    if invalid := set(frame["quality"]) - set(Quality):
        raise SchemaError(f"unknown quality values {sorted(invalid)}")
    if not (frame["value"].isna() == (frame["quality"] == Quality.MISSING)).all():
        raise SchemaError("a value must be null exactly when its quality is 'missing'")
    if np.isinf(frame["value"]).any():
        raise SchemaError("values must be finite")

    try:
        return pa.Table.from_pandas(
            frame[expected], schema=OBSERVATION_SCHEMA, preserve_index=False
        ).replace_schema_metadata(OBSERVATION_SCHEMA.metadata)
    except (pa.ArrowInvalid, pa.ArrowTypeError) as error:
        raise SchemaError(str(error)) from error
