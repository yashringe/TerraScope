# TerraScope

**Scientific Data Intelligence & Environmental Research Platform**

TerraScope retrieves environmental data from independent sources and turns it into validated,
traceable observations for reproducible analysis. It is an independent portfolio project.

## Status

All parts of milestone 1 of 7 are built.

| Part | State |
|---|---|
| Canonical observation model | Done |
| DWD station connector (temperature, precipitation) | Done |
| Versioned storage, database and ingestion service | Done |
| Job queue and worker, with retries, cancellation and crash recovery | Done |
| REST API, command line, Docker image | Done |
| Mean over a period, with the provenance of every result | Done |
| Second data source, 48 stations and quality reports | Next, in milestone 2 |

## Try it

You need [uv](https://docs.astral.sh/uv/). It installs Python 3.13 if necessary.

```console
uv sync
uv run python examples/dwd_station.py 03164 2025
```

The example downloads the station near Marburg directly from DWD and prints its yearly summary.

To run the whole system, you also need [Docker](https://docs.docker.com/get-docker/). Copy
`.env.example` to `.env`, choose a password and an API key, and run:

```console
docker compose up -d --build --wait
docker compose exec worker terrascope ingest 03164 1991-01-01 2026-01-01
```

This starts the database, the API and a worker, and stores a station as a dataset version. Run the
second command again: it returns the same version instead of storing a copy.

Use the version ID from the output to calculate a mean, and the run ID to see where it comes from:

```console
docker compose exec worker terrascope mean VERSION_ID 03164 2007-01-01 2026-01-01
docker compose exec worker terrascope provenance RUN_ID
```

The API is at <http://localhost:8000>, and its interactive documentation at
<http://localhost:8000/docs>. Everyone on this computer can read. Changing something needs the API key:

```console
curl http://localhost:8000/api/v1/datasets
curl http://localhost:8000/api/v1/ingestions -H "Authorization: Bearer YOUR_KEY" -H "Content-Type: application/json" -d @examples/ingestion.json
```

In PowerShell, write `curl.exe` instead of `curl`. `docker compose exec worker terrascope --help`
lists the other commands. `docker compose down` stops everything and keeps the data.

### Without the application containers

For development, run only the database in Docker, and the rest directly:

```console
docker compose up -d --wait database
uv run terrascope migrate
uv run terrascope worker
```

This uses the `storage` directory instead of the Docker volume. A database belongs to exactly one
storage directory, and TerraScope refuses to start with the wrong one. To change between the two
ways, delete all stored data first with `docker compose down --volumes`, and the `storage` directory.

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
src/terrascope/analytics/    calculations. No I/O
src/terrascope/services/     ingestion, analysis, provenance, the execution of runs, and how the parts are connected
src/terrascope/api/          REST API and system metrics
src/terrascope/worker.py     the process that performs queued runs
src/terrascope/cli.py        the `terrascope` command
data/samples/                small real samples with licence and changes documented
docs/                        dataset cards, decisions and walkthroughs
```

Start with the walkthroughs: [Versioned storage](docs/walkthroughs/02-versioned-storage.md),
[Job queue](docs/walkthroughs/03-job-queue.md),
[API, command line and Docker](docs/walkthroughs/04-api-cli-docker.md) and
[Mean and provenance](docs/walkthroughs/05-mean-and-provenance.md).

## Data licence

DWD data: Deutscher Wetterdienst, CC BY 4.0. The code is under the MIT licence.
