"""A worker that is killed after one publishing step. Started by test_crash as a process.

Arguments: DATABASE_URL STORAGE_DIR PARQUET_FILE RUN_ID ATTEMPT STEP
"""

import os
import sys
from pathlib import Path
from uuid import UUID

import pyarrow.parquet as pq

from terrascope.storage.database import create_engine
from terrascope.storage.files import FileStore
from terrascope.storage.runs import Attempt
from terrascope.storage.versions import Step, VersionStore

EXIT_CODE = 86


def main() -> None:
    url, storage, source, run_id, number, last_step = sys.argv[1:]

    def die(step: Step) -> None:
        if step == last_step:
            os._exit(EXIT_CODE)  # No exception handler, finally block or flush runs.

    store = VersionStore(create_engine(url), FileStore(Path(storage)), after_step=die)
    store.publish(Attempt(UUID(run_id), int(number)), "test-dataset", pq.read_table(source), {})


if __name__ == "__main__":
    main()
