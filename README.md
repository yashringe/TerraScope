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
| Versioned storage and database | Next |
| Job queue, REST API, command line, Docker | Planned in milestone 1 |

## Try it

You need [uv](https://docs.astral.sh/uv/). It installs Python 3.13 if necessary.

```console
uv sync
uv run python examples/dwd_station.py 03164 2025
```

The example downloads the station near Marburg directly from DWD and prints its yearly summary.

## Checks

```console
uv run pytest --cov          # offline tests
uv run pytest -m live        # one test against the real DWD server
uv run ruff check . && uv run mypy && uv run lint-imports
```

## Structure

```text
src/terrascope/domain/       variables, periods, observation table. No I/O
src/terrascope/providers/    one module per data source, behind a common contract
data/samples/                small real samples with licence and changes documented
docs/                        dataset cards, decisions and walkthroughs
```

Start with the [first walkthrough](docs/walkthroughs/01-dwd-connector.md).

## Data licence

DWD data: Deutscher Wetterdienst, CC BY 4.0. The code is under the MIT licence.
