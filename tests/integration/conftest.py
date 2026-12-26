"""A fresh database for the test run, emptied before every test."""

import os
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pyarrow as pa
import pytest
import sqlalchemy as sa

from terrascope.domain.periods import DatePeriod
from terrascope.providers.dwd import HOST
from terrascope.providers.dwd.parser import parse_archive
from terrascope.providers.http import HttpClient
from terrascope.storage import queue, runs
from terrascope.storage.database import create_engine, upgrade
from terrascope.storage.files import FileStore
from terrascope.storage.runs import Attempt
from terrascope.storage.schema import dataset, metadata
from tests.unit.test_dwd_provider import LISTINGS

DATASET = "test-dataset"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if Path(__file__).parent in item.path.parents:
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """Create a database with a random name, so no existing data can be touched."""
    server = os.environ.get("TERRASCOPE_TEST_DATABASE_URL")
    if server is None:
        pytest.fail("set TERRASCOPE_TEST_DATABASE_URL to a PostgreSQL server")
    name = f"terrascope_test_{uuid4().hex}"
    admin = sa.create_engine(server, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(sa.text(f"CREATE DATABASE {name}"))
    try:
        yield sa.make_url(server).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as connection:
            connection.execute(sa.text(f"DROP DATABASE {name} WITH (FORCE)"))
        admin.dispose()


@pytest.fixture(scope="session")
def migrated(database_url: str) -> Iterator[sa.Engine]:
    engine = create_engine(database_url)
    upgrade(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def engine(migrated: sa.Engine) -> sa.Engine:
    names = ", ".join([*metadata.tables, "procrastinate_jobs", "procrastinate_workers"])
    with migrated.begin() as connection:
        connection.execute(sa.text(f"TRUNCATE {names} CASCADE"))
        connection.execute(
            sa.insert(dataset).values(
                id=DATASET,
                title="Test",
                provider="Test",
                origin="synthetic",
                licence="none",
                attribution="none",
                documentation_url="https://example.invalid",
            )
        )
    return migrated


@pytest.fixture
def files(tmp_path: Path) -> FileStore:
    return FileStore(tmp_path / "storage")


@pytest.fixture(scope="session")
def table(historical_sample: bytes) -> pa.Table:
    """Real observations from the station sample."""
    period = DatePeriod(date(1991, 1, 1), date(2100, 1, 1))
    return parse_archive(historical_sample, "03164", period).observations


def new_run(engine: sa.Engine) -> UUID:
    with engine.begin() as connection:
        run_id, _ = runs.create_run(connection, "ingestion", {"dataset_id": DATASET})
        queue.dispatch(connection, run_id)
        return run_id


def new_attempt(engine: sa.Engine, run_id: UUID | None = None) -> Attempt:
    run_id = run_id or new_run(engine)
    with engine.begin() as connection:
        return runs.start_attempt(connection, run_id, "test")


class FakeDwd:
    """Serves the recorded archives, and can fail for one release."""

    def __init__(self, historical: bytes, recent: bytes) -> None:
        self.archives = {"historical": historical, "recent": recent}
        self.failures: dict[str, httpx.Response] = {}
        self.downloads: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.rstrip("/").split("/")
        if parts[-1] in LISTINGS:
            return httpx.Response(200, text=LISTINGS[parts[-1]])
        role = parts[-2]
        self.downloads.append(role)
        return self.failures.get(role) or httpx.Response(200, content=self.archives[role])

    def client(self) -> HttpClient:
        transport = httpx.MockTransport(self)
        return HttpClient(
            frozenset({HOST}), client=httpx.Client(transport=transport), max_attempts=1
        )
