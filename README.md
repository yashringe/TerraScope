# TerraScope

**Scientific Data Intelligence & Environmental Research Platform**

TerraScope answers questions such as "Did it get warmer in Germany?" from public measurements, and shows for
every number where it came from. It downloads data from the German weather service, a weather model and NASA
satellites, checks it, calculates changes with their uncertainty, and can repeat every result.

It is an independent portfolio project.

An example from its report about 48 stations: from 2015 to 2025, the temperature in Germany rose by 0.75 °C. The
95% interval reaches from -0.27 to +1.78 °C and includes zero, so the report calls this no clear change.

![The TerraScope dashboard with the change in temperature and rain in Germany](docs/images/dashboard.png)

## Start the demo

You need [Docker](https://docs.docker.com/get-docker/) and [Git](https://git-scm.com/). No account is necessary.

```console
git clone https://github.com/yashringe/TerraScope.git
cd TerraScope
cp .env.example .env
docker compose up -d --build --wait
docker compose exec worker terrascope demo
```

The first start takes some minutes, because Docker downloads and builds everything. The demo itself takes less
than a minute. It downloads 35 years of daily weather in Potsdam, looks for gaps, estimates the change
since 2015, repeats the calculation, shows where the result came from and answers a question. It prints the
command for each step, so you can continue on your own.

Then open the dashboard at <http://localhost:8000>. It shows the places with data on a map, charts for each
place, the results with their uncertainty, and links to the reports.

`docker compose down` stops everything and keeps the data. `docker compose down --volumes` also deletes the data.

## What it can do

- **Three kinds of sources:** daily values of DWD stations, the ERA5 weather model through Open-Meteo, and the
  vegetation index from NASA satellites.
- **Versions that never change,** with quality reports. Missing values stay missing and are counted.
- **Calculations with uncertainty:** statistics, seasons, correlation, unusual months and observed change.
- **A study of Germany** with 48 stations chosen by a fixed rule, a test of how much the answer depends on
  choices, and a report as a web page.
- **Provenance:** every result leads back to the downloaded files, and `rerun` checks that it can be repeated.
- **An assistant** that turns a question into a checked plan, with or without a language model. It was
  [measured with 80 conversations](docs/findings/assistant.md), and not all targets were reached.
- **A dashboard** in the browser, which only reads.
- **Several ways in:** command line, REST API, and tools for other programs through MCP.
- **Work in the background** that survives crashes and respects the limits of the free services.

What came out so far: [temperature and rain in Germany](docs/findings/change-2015-2025.md) and
[vegetation in Hesse](docs/findings/vegetation-hesse-2015-2025.md), both from 2015 to 2025.

[How TerraScope works](docs/walkthrough.md) is a short tour, [architecture](docs/architecture.md) shows how the
parts fit together, and [limitations](docs/limitations.md) says what the results cannot tell you.

## Use it

### One station

```console
docker compose exec worker terrascope ingest 03164 1991-01-01 2026-01-01
```

This stores the station near Marburg as a dataset version. Run the command again: it returns the same
version instead of storing a copy.

Use the version ID from the output to calculate a mean, and the run ID to see where it comes from:

```console
docker compose exec worker terrascope mean VERSION_ID 03164 2007-01-01 2026-01-01
docker compose exec worker terrascope provenance RUN_ID
```

The dashboard at <http://localhost:8000> shows the station with its charts. The API is under `/api/v1`, and its
interactive documentation at <http://localhost:8000/docs>. Everyone on this computer can read. Changing something needs an API key, which
you choose in `.env`. Run `docker compose up -d --wait` afterwards:

```console
curl http://localhost:8000/api/v1/datasets
curl http://localhost:8000/api/v1/ingestions -H "Authorization: Bearer YOUR_KEY" -H "Content-Type: application/json" -d @examples/ingestion.json
```

In PowerShell, write `curl.exe` instead of `curl`. `docker compose exec worker terrascope --help`
lists the other commands.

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

If something is missing, the assistant asks for it, and you can answer in the same window. Both questions
need the panel from above. Without it, use the number of a station, such as "at station 03987". The API offers the same under `/api/v1/assistant/sessions`.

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

You need [uv](https://docs.astral.sh/uv/), which installs Python 3.13 if necessary. For development, run only the database in Docker, and the rest directly:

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
src/terrascope/reports/      the dashboard and the reports, without any script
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
