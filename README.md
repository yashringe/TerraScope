# TerraScope

**Scientific Data Intelligence & Environmental Research Platform**

TerraScope retrieves environmental data from independent sources and turns it into validated,
traceable observations for reproducible analysis. It is an independent portfolio project.

## Status

Milestones 1 to 6 of 7 are built.

| Part | State |
|---|---|
| Canonical observation model | Done |
| DWD station connector (temperature, precipitation) | Done |
| Versioned storage, database and ingestion service | Done |
| Job queue and worker, with retries, cancellation and crash recovery | Done |
| REST API, command line, Docker image | Done |
| Mean over a period, with the provenance of every result | Done |
| Second data source: ERA5 through Open-Meteo, within its call limits | Done |
| Panel of 48 stations by a documented rule, with a report | Done |
| Quality reports, and comparison of the two sources | Done |
| Statistics, seasons, correlation, unusual months and observed change, with uncertainty | Done |
| Study of a region with a sensitivity test and an HTML report | Done |
| Repeating a run and comparing the results | Done |
| Assistant that turns a question into a checked plan, with or without a language model | Done |
| Evaluation of the assistant with 80 conversations | Done |
| Tools for other programs through MCP | Done |
| Vegetation index of the German states from satellite images | Done |
| Release: a complete demo and the last documents | Next, in milestone 7 |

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

### A panel of stations and a second source

```console
docker compose exec worker terrascope panel select
docker compose exec worker terrascope panel ingest PANEL_ID dwd-daily-kl 1991-01-01 2026-01-01
docker compose exec worker terrascope panel ingest PANEL_ID era5-hourly 2025-01-01 2026-01-01
docker compose exec worker terrascope panel status PANEL_ID
docker compose exec worker terrascope quality VERSION_ID
```

The first command examines all active DWD stations and downloads about 220 MB. The report about the
panel is at `http://localhost:8000/api/v1/panels/PANEL_ID/report`. The free service of Open-Meteo has
a daily limit: one year for 48 stations takes some minutes, and eleven years a little more than a day,
because TerraScope waits for the next day's limit and continues by itself.

### How did the weather change?

A study needs the panel for 1991 to 2025. `--candidates` also retrieves the suitable stations that
were not chosen, which the sensitivity test uses for its random panels:

```console
docker compose exec worker terrascope panel ingest PANEL_ID dwd-daily-kl 1991-01-01 2026-01-01 --candidates
docker compose exec worker terrascope panel ingest PANEL_ID era5-hourly 2015-01-01 2026-01-01
docker compose exec worker terrascope study PANEL_ID
docker compose exec worker terrascope rerun RUN_ID
```

The report is at `http://localhost:8000/api/v1/runs/RUN_ID/report`. Without ERA5, the study works too,
but calls its sensitivity test incomplete. `statistics`, `seasons`, `trend` and `correlate` answer
smaller questions about single stations.

### How green is a state?

```console
docker compose exec worker terrascope ingest DE-HE 2015-01-01 2026-01-01 --dataset modis-ndvi-16day
docker compose exec worker terrascope seasons VERSION_ID DE-HE 2015-01-01 2026-01-01 --variable vegetation_index
docker compose exec worker terrascope trend VERSION_ID DE-HE 2015-01-01 2026-01-01 --variable vegetation_index
```

The first command downloads satellite images of Hesse from NASA and averages them. Eleven years need
about 2 GB of space and one to two hours, because the service is slow. If it does not answer, run the
command again later: it continues with the files it has. The other states work the same way, with codes
such as `DE-BY` for Bavaria, which needs three times as many files. `correlate` compares the index with the
weather of a station. A second satellite, `viirs-ndvi-16day`, ends in June 2024 and serves as a comparison.
The numbers for Hesse are in [a finding](docs/findings/vegetation-hesse-2015-2025.md).

### Ask in plain language

```console
docker compose exec worker terrascope ask "Show me temperature trends in Germany between 2015 and 2025"
docker compose exec worker terrascope ask "What was the average rainfall in Marburg?"
```

If something is missing, the assistant asks for it, and you can answer in the same window. Questions
about Germany need the panel from above. The API offers the same under `/api/v1/assistant/sessions`.

This works at once with fixed rules, which understand plainly worded English. For freer questions,
connect a language model in `.env` and run `docker compose up -d --wait`. `.env.example` shows how, for
a free model on your own computer (Ollama) and for a provider with a key. **Your questions and the
results of the calculations are sent to the address you choose.** No numbers come from the model.

To measure how often the assistant is right:

```console
docker compose exec worker terrascope evaluate --rules
docker compose exec worker terrascope evaluate --held-out
```

The second command uses your model for 30 conversations. My results are in
[docs/findings/assistant.md](docs/findings/assistant.md).

### Use it from another program

Programs with a language model can call the calculations through the
[Model Context Protocol](https://modelcontextprotocol.io/) (MCP). Such a program starts TerraScope by
itself. Most of them read a file with this content, with the path of your own copy:

```json
{
  "mcpServers": {
    "terrascope": {
      "command": "docker",
      "args": ["compose", "-f", "C:/path/to/TerraScope/compose.yaml", "exec", "-T", "worker", "terrascope", "mcp"]
    }
  }
}
```

The containers must be running. To look at the tools without a language model, use the
[MCP Inspector](https://github.com/modelcontextprotocol/inspector), which needs Node.js:

```console
npx @modelcontextprotocol/inspector docker compose exec -T worker terrascope mcp
```

The tools search datasets and stations, start calculations and return results with their origin. They
cannot download data. **The other program sees the results and may send them to its own provider.**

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
uv run pytest -m live              # five tests against the real servers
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
src/terrascope/reference/    coast, built-up areas and states from Natural Earth
src/terrascope/reports/      HTML reports with figures, without any script
src/terrascope/assistant/    reading a question, planning, checking and writing the answer. No I/O except the model
src/terrascope/evaluation/   80 conversations with known outcomes, and how they are measured
src/terrascope/services/     ingestion, panels, quality, analysis, provenance, the execution of runs, and how the parts are connected
src/terrascope/api/          REST API and system metrics
src/terrascope/mcp/          tools for other programs through MCP
src/terrascope/worker.py     the process that performs queued runs
src/terrascope/cli.py        the `terrascope` command
data/samples/                small real samples with licence and changes documented
docs/                        a tour of the code, dataset cards, decisions and findings
```

[How TerraScope works](docs/walkthrough.md) is a short tour of the features and the code.

## Data licence

- DWD data: Deutscher Wetterdienst, CC BY 4.0.
- ERA5 and ERA5-Land: [Weather data by Open-Meteo.com](https://open-meteo.com/), CC BY 4.0. Contains
  modified Copernicus Climate Change Service information. The free service is for non-commercial use.
- Vegetation index: Didan, K.: MODIS/Aqua Vegetation Indices 16-Day L3 Global 250m SIN Grid V061,
  <https://doi.org/10.5067/MODIS/MYD13Q1.061>, and Didan, K., Barreto, A.: VIIRS/NPP Vegetation Indices
  16-Day L3 Global 500m SIN Grid V002, <https://doi.org/10.5067/VIIRS/VNP13A1.002>. NASA LP DAAC,
  retrieved through ORNL DAAC.
- Coast, built-up areas and state borders: Natural Earth, public domain.

The code is under the MIT licence.
