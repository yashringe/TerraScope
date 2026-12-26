# TerraScope

**Scientific Data Intelligence & Environmental Research Platform**

TerraScope retrieves environmental data from independent sources and turns it into validated,
traceable observations for reproducible analysis. It is an independent portfolio project.

## Status

Milestone 1 of 7 is in progress.

| Part | State |
|---|---|
| Canonical observation model | Done |
| DWD station connector (temperature, precipitation) | Done |
| Versioned storage, database and ingestion service | Done |
| Job queue and worker, with retries, cancellation and crash recovery | Done |
| REST API, command line, Docker image | Next in milestone 1 |

## Try it

You need [uv](https://docs.astral.sh/uv/). It installs Python 3.13 if necessary.

```console
uv sync
uv run python examples/dwd_station.py 03164 2025
```

The example downloads the station near Marburg directly from DWD and prints its yearly summary.

To store a station as a dataset version, you also need [Docker](https://docs.docker.com/get-docker/).
Copy `.env.example` to `.env`, choose a password, and run:

```console
docker compose up -d --wait
uv run python -m terrascope.worker
```

The worker keeps running. In a second terminal, queue some work:

```console
uv run python examples/ingest_station.py 03164 1991-01-01 2026-01-01
```

Run the second command again: it returns the same version instead of storing a copy. To see crash
recovery, kill the worker during a run and start it again. The run continues after about a minute.

## Checks

```console
uv run pytest                      # unit tests, no database or network needed
uv run pytest -m "not live" --cov  # adds the database tests
uv run pytest -m live              # one test against the real DWD server
uv run ruff check . && uv run mypy && uv run lint-imports
```

The database tests need `TERRASCOPE_TEST_DATABASE_URL`, which can have the same value as
`TERRASCOPE_DATABASE_URL`. They create a temporary database and delete it afterwards.

## Structure

```text
src/terrascope/domain/       variables, periods, observation table. No I/O
src/terrascope/providers/    one module per data source, behind a common contract
src/terrascope/storage/      database, Parquet versions, raw files, reconciliation
src/terrascope/services/     ingestion, and the execution of runs
src/terrascope/worker.py     the process that performs queued runs
data/samples/                small real samples with licence and changes documented
docs/                        dataset cards, decisions and walkthroughs
```

Start with the walkthroughs: [1. DWD connector](docs/walkthroughs/01-dwd-connector.md),
[2. Versioned storage](docs/walkthroughs/02-versioned-storage.md) and
[3. Job queue](docs/walkthroughs/03-job-queue.md).

## Data licence

DWD data: Deutscher Wetterdienst, CC BY 4.0. The code is under the MIT licence.
