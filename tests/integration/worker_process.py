"""A real worker with recorded DWD files and short times. Started by test_worker.

Arguments: DATABASE_URL STORAGE_DIR [PAUSE_FILE]. With a pause file, the worker creates it
when it is about to download, and waits until the file is gone.
"""

import logging
import sys
import time
from pathlib import Path

import httpx

from terrascope import worker
from terrascope.providers.dwd import HOST
from terrascope.providers.http import HttpClient
from terrascope.services.system import assemble
from terrascope.storage.database import create_engine
from terrascope.storage.files import FileStore
from tests.conftest import SAMPLES
from tests.integration.conftest import FakeDwd

TIMING = worker.Timing(heartbeat=0.2, stalled_after=1.5, shutdown=0.5, recovery_cron="* * * * * *")


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    pause = Path(sys.argv[3]) if len(sys.argv) > 3 else None
    dwd = FakeDwd(*((SAMPLES / f"03164_{r}.zip").read_bytes() for r in ("historical", "recent")))

    def respond(request: httpx.Request) -> httpx.Response:
        if pause and request.url.path.endswith("_hist.zip"):
            pause.touch()
            while pause.exists():
                time.sleep(0.02)
        return dwd(request)

    client = httpx.Client(transport=httpx.MockTransport(respond))
    with HttpClient(frozenset({HOST}), client=client) as http:
        system = assemble(create_engine(sys.argv[1]), FileStore(Path(sys.argv[2])), http)
        worker.run(system, TIMING)


if __name__ == "__main__":
    main()
