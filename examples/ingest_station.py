"""Store one DWD station as a dataset version. Usage: ingest_station.py STATION_ID FROM TO.

Dates are ISO dates, and TO is not included. This script only queues the work and waits. A
worker must run in another terminal: python -m terrascope.worker
"""

import sys
import time
from datetime import date

import sqlalchemy as sa

from terrascope.config import Settings
from terrascope.domain.lifecycle import FINAL_RUN_STATUSES, RunStatus
from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import RetrievalRequest
from terrascope.providers.dwd import HOST, DwdDailyProvider
from terrascope.providers.http import HttpClient
from terrascope.services.ingestion import IngestionService
from terrascope.storage.database import create_engine, upgrade
from terrascope.storage.files import FileStore
from terrascope.storage.schema import run
from terrascope.storage.versions import VersionStore


def main(station: str, start: date, end: date) -> None:
    """Queue the ingestion, follow its status and read the result."""
    settings = Settings()
    engine = create_engine(settings.database_url.get_secret_value())
    upgrade(engine)
    files = FileStore(settings.storage_dir)

    with HttpClient(frozenset({HOST})) as http:
        service = IngestionService(engine, files, DwdDailyProvider(http))
        run_id = service.submit(RetrievalRequest(station, DatePeriod(start, end)))

    print(f"Run      {run_id}")
    status = None
    while status not in FINAL_RUN_STATUSES:
        with engine.connect() as connection:
            row = connection.execute(sa.select(run).where(run.c.id == run_id)).one()
        if row.status != status:
            status = row.status
            print(f"         {status}, attempt {row.current_attempt}")
        time.sleep(0.5)

    if status == RunStatus.SUCCEEDED:
        table = VersionStore(engine, files).read(row.output_version_id)
        print(f"Version  {row.output_version_id}")
        print(f"Rows     {table.num_rows}")
    else:
        print(f"Error    {row.error}")
    engine.dispose()


if __name__ == "__main__":
    main(sys.argv[1], date.fromisoformat(sys.argv[2]), date.fromisoformat(sys.argv[3]))
