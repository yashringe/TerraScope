"""Combine DWD's yearly "historical" release with its rolling "recent" release."""

from dataclasses import dataclass

import pandas as pd
import pyarrow as pa

from terrascope.domain.errors import SchemaError
from terrascope.domain.observations import to_observation_table

_KEY = ["location_id", "variable", "interval_start"]


@dataclass(frozen=True, slots=True)
class MergeResult:
    """Merged observations, with a record of what the merge replaced."""

    observations: pa.Table
    replaced_rows: int
    changed_values: int
    """How many replaced rows had a different value or were missing on one side only."""


def merge_releases(historical: pa.Table, recent: pa.Table) -> MergeResult:
    """Merge two releases, preferring historical rows because their quality control is final.

    Raises:
        SchemaError: If either release contains the same observation twice.
    """
    old, new = historical.to_pandas(), recent.to_pandas()
    for name, frame in (("historical", old), ("recent", new)):
        if frame.duplicated(_KEY).any():
            raise SchemaError(f"{name} release contains duplicate observations")

    overlap = new.merge(old, on=_KEY, suffixes=("_recent", "_historical"))
    both_missing = overlap["value_recent"].isna() & overlap["value_historical"].isna()
    changed = (overlap["value_recent"] != overlap["value_historical"]) & ~both_missing

    combined = pd.concat([old, new], ignore_index=True)
    combined = combined.drop_duplicates(_KEY, keep="first").sort_values(_KEY, ignore_index=True)
    return MergeResult(
        observations=to_observation_table(combined),
        replaced_rows=len(overlap),
        changed_values=int(changed.sum()),
    )
