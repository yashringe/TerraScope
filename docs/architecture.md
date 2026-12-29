# Architecture

TerraScope is one Python package that runs as two processes: an API and a worker. Both use the same
PostgreSQL database and the same storage directory.

```mermaid
flowchart TB
    subgraph entry [Entry points]
        CLI[Command line]
        API[REST API]
        MCP[MCP server]
    end
    Worker[Worker]
    Services[Services]
    Assistant[Assistant]
    Providers[Providers]
    Analytics[Analytics]
    Storage[Storage]
    DB[(PostgreSQL)]
    Files[(Parquet and raw files)]
    Sources["DWD, Open-Meteo, NASA"]
    Model["Language model, optional"]

    CLI --> Services
    API --> Services
    MCP --> Services
    Worker --> Services
    Services --> Assistant
    Services --> Providers
    Services --> Analytics
    Services --> Storage
    Assistant -.-> Model
    Providers --> Sources
    Storage --> DB
    Storage --> Files
```

Dependencies only point down. An automated check (`uv run lint-imports`) enforces this, so calculations can
never reach the network or the database, and the API contains no SQL.

The API process also serves the dashboard. Its pages are written on the server, without any script, and can only
read.

## What happens to a request

1. The command line, the API or the assistant writes a **run** and a job into the database, in one
   transaction.
2. The worker takes the job. For a download, a **provider** plans which files are needed, fetches them and
   turns them into one common table. The original files are kept with their SHA-256.
3. The table becomes a **dataset version**: written as Parquet, checked, and then made visible. A version
   never changes.
4. A calculation reads versions, never files from a provider. Its result is stored with the run.
5. Every run knows its inputs, parameters and software. **Provenance** follows these links back to the
   downloaded file.

## The parts

| Part | Responsibility | It must not |
|---|---|---|
| `domain/` | Variables, periods, the common table | know any other part |
| `providers/` | One module for each source, behind one contract | use the database |
| `storage/` | Versions, raw files, the queue, repair after a crash | calculate |
| `analytics/` | All calculations, as functions of tables | use the network or the database |
| `assistant/` | Turn a question into a checked plan, and results into text | calculate, or reach data directly |
| `services/` | Connect the parts to complete tasks | |
| `reports/` | Reports and the pages of the dashboard | read data or calculate results |
| `api/`, `mcp/`, `cli.py`, `worker.py` | Translate between the outside and the services | contain rules of their own |

## Design goals and what was measured

Measured on 29 December 2026 in Docker, on a computer with four processor cores.

| Goal | Result |
|---|---|
| A repeated run gives the same result, within 1e-9 | A study with 3,682 values was repeated without any difference |
| Reading metadata takes less than 200 ms in 95% of requests | At most 8 ms for four kinds of requests, one user at a time. The start page of the dashboard with 182 places took 83 ms |
| An analysis of stored data takes less than 10 s | Reached for all operations on single stations (0.3 s or less). **Missed** by the full study with 500 random panels, which took 5 to 14 s |
| Tests cover at least 90% of the branches in the domain and the calculations, and 80% of everything | 97% and 89%. Counting lines as well, 99% and 96% |
| A crash never shows a half-finished version | Tested by killing the worker at each step |

The reasons behind the design are in [decisions](decisions/). What the system cannot do is in
[limitations](limitations.md).
