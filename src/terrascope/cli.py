"""The ``terrascope`` command."""

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

import typer
import uvicorn
from pydantic import ValidationError

from terrascope import worker as worker_process
from terrascope.analytics.mean import MeanInputs
from terrascope.api.app import create_app
from terrascope.config import Settings
from terrascope.domain.errors import NotFoundError, TerraScopeError
from terrascope.domain.lifecycle import FINAL_RUN_STATUSES, RunStatus
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN
from terrascope.providers.base import RetrievalRequest
from terrascope.services import execution
from terrascope.services.provenance import Reproducibility
from terrascope.services.system import System, http_client, open_system
from terrascope.storage.database import DatabaseUnavailableError, create_engine, upgrade
from terrascope.storage.reconcile import Reconciler

app = typer.Typer(
    help="Environmental observations with their provenance.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
runs = typer.Typer(help="Show and cancel runs.", no_args_is_help=True)
app.add_typer(runs, name="runs")

Day = Annotated[datetime, typer.Argument(formats=["%Y-%m-%d"])]


@contextmanager
def _errors() -> Iterator[None]:
    """Turn expected errors into one line and exit code 1. Anything else is a bug."""
    try:
        yield
    except DatabaseUnavailableError as error:
        typer.echo("Error: the database cannot be reached. Is it running?", err=True)
        raise typer.Exit(1) from error
    except ValidationError as error:
        messages = "; ".join(item["msg"].removeprefix("Value error, ") for item in error.errors())
        typer.echo(f"Error: {messages}", err=True)
        raise typer.Exit(1) from error
    except (TerraScopeError, ValueError) as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(1) from error


@contextmanager
def _system() -> Iterator[System]:
    with _errors(), http_client() as http:
        system = open_system(Settings(), http)
        try:
            yield system
        finally:
            system.engine.dispose()


@app.command()
def migrate() -> None:
    """Create or upgrade the database tables."""
    with _errors():
        engine = create_engine(Settings().database_url.get_secret_value())
        upgrade(engine)
        engine.dispose()
    typer.echo("The database is up to date.")


@app.command()
def worker() -> None:
    """Perform queued runs until stopped with Ctrl+C."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with _system() as system:
        worker_process.run(system)


@app.command()
def api(
    host: Annotated[str, typer.Option(help="0.0.0.0 allows other computers")] = "127.0.0.1",
    port: int = 8000,
) -> None:
    """Serve the REST API. Its documentation is at /docs."""
    with _system() as system:
        uvicorn.run(create_app(system, Settings().api_key), host=host, port=port)


@app.command()
def ingest(
    station: Annotated[str, typer.Argument(help="DWD station ID, such as 03164")],
    start: Day,
    end: Annotated[datetime, typer.Argument(formats=["%Y-%m-%d"], help="Not included")],
    wait: Annotated[bool, typer.Option(help="Wait for the result. Needs a worker")] = True,
) -> None:
    """Store the daily observations of a DWD station as a dataset version."""
    with _system() as system:
        period = DatePeriod(start.date(), end.date())
        run_id = system.ingestion.submit(RetrievalRequest(station, period))
        typer.echo(f"Run      {run_id}")
        if wait and _follow(system, run_id) != RunStatus.SUCCEEDED:
            raise typer.Exit(1)


@app.command()
def mean(
    version: Annotated[UUID, typer.Argument(help="ID of a dataset version")],
    station: Annotated[str, typer.Argument(help="DWD station ID, such as 03164")],
    start: Day,
    end: Annotated[datetime, typer.Argument(formats=["%Y-%m-%d"], help="Not included")],
    variable: str = AIR_TEMPERATURE_MEAN.name,
    wait: Annotated[bool, typer.Option(help="Wait for the result. Needs a worker")] = True,
) -> None:
    """Calculate the mean of a variable over a period."""
    with _system() as system:
        inputs = MeanInputs(
            version_id=version,
            location_id=station,
            variable=variable,
            start=start.date(),
            end=end.date(),
        )
        run_id = system.analysis.submit(inputs)
        typer.echo(f"Run      {run_id}")
        if wait and _follow(system, run_id) != RunStatus.SUCCEEDED:
            raise typer.Exit(1)


@app.command()
def provenance(
    record_id: Annotated[UUID, typer.Argument(help="ID of a run or a dataset version")],
) -> None:
    """Show where a result or a dataset version comes from."""
    with _system() as system:
        try:
            origin = system.provenance.of_run(record_id)
        except NotFoundError:
            origin = system.provenance.of_version(record_id)
        _origin(origin)


@runs.command("list")
def list_runs(limit: Annotated[int, typer.Option(min=1, max=100)] = 20) -> None:
    """Show the newest runs."""
    with _system() as system:
        for run in system.catalogue.runs(limit).items:
            created = run["created_at"].astimezone().strftime("%Y-%m-%d %H:%M")
            typer.echo(f"{run['id']}  {created}  {run['status']:<10} {_describe(run)}")


@runs.command("show")
def show_run(run_id: UUID) -> None:
    """Show a run and its attempts."""
    with _system() as system:
        run = system.catalogue.run(run_id)
        typer.echo(f"Request  {_describe(run)}")
        typer.echo(f"Status   {run['status']}")
        _result(system, run)
        for attempt in run["attempts"]:
            line = f"Attempt  {attempt['number']}: {attempt['outcome'] or 'running'}"
            typer.echo(line + (f", {attempt['error']}" if attempt["error"] else ""))


@runs.command("cancel")
def cancel_run(run_id: UUID) -> None:
    """Cancel a waiting run, or ask a running one to stop."""
    with _system() as system:
        status = execution.cancel(system.engine, run_id)
    typer.echo("Cancelled." if status == RunStatus.CANCELLED else "Will stop at a checkpoint.")


@app.command()
def reconcile(
    apply: Annotated[bool, typer.Option("--apply", help="Change something")] = False,
    checksums: Annotated[bool, typer.Option("--checksums", help="Read every file")] = False,
) -> None:
    """Compare the database with the stored files. Without --apply, it only reports."""
    with _system() as system:
        findings = Reconciler(system.engine, system.files).run(
            dry_run=not apply, verify_checksums=checksums
        )
        for finding in findings:
            typer.echo(f"{finding.action}: {finding.subject}")
        typer.echo(f"{len(findings)} differences{'' if apply else ', nothing was changed'}")


def _follow(system: System, run_id: UUID, sleep: Callable[[float], None] = time.sleep) -> RunStatus:
    """Print each change of status until the run ends."""
    shown = None
    while True:
        run = system.catalogue.run(run_id)
        status = RunStatus(run["status"])
        if (status, run["current_attempt"]) != shown:
            shown = (status, run["current_attempt"])
            typer.echo(f"Status   {status}" + (f", attempt {shown[1]}" if shown[1] else ""))
        if status in FINAL_RUN_STATUSES:
            _result(system, run)
            return status
        sleep(0.5)


def _result(system: System, run: dict[str, Any]) -> None:
    if run["error"]:
        typer.echo(f"Error    {run['error']}")
    if run["result"]:
        _analysis(run["result"])
    if run["output_version_id"]:
        version = system.catalogue.version(run["output_version_id"])
        typer.echo(f"Version  {version['id']}")
        typer.echo(f"Rows     {version['row_count']}")
        typer.echo(version["attribution"])


def _analysis(result: dict[str, Any]) -> None:
    if result["value"] is None:
        typer.echo(f"No value {result['reason']}")
    else:
        typer.echo(f"Value    {result['value']:.2f} {result['unit']}")
    typer.echo(
        f"Days     {result['days_used']} of {result['days_expected']} used,"
        f" {result['days_missing']} missing, {result['days_rejected']} rejected,"
        f" {result['days_absent']} absent"
    )
    for warning in result["warnings"]:
        typer.echo(f"Warning  {warning}")


def _origin(origin: dict[str, Any], indent: str = "") -> None:
    """Print a provenance record, and below it that of each input."""
    run, software = origin["run"], origin["software"]
    lines = [f"Run      {run['id']} {run['status']}", f"Request  {_describe(run)}"]
    if software:
        source, python = software["source_hash"][:12], software["python"]
        lines.append(f"Software TerraScope {software['terrascope']}, source {source}")
        lines.append(f"         Python {python} on {software['system']} {software['machine']}")
    for download in origin["downloads"]:
        lines.append(f"Download {download['url']}")
        state = "stored" if download["stored"] else "no longer stored"
        lines.append(f"         {download['retrieved_at']:%Y-%m-%d %H:%M} UTC, {state}")
        lines.append(f"         SHA-256 {download['sha256']}")
    if origin["reproducibility"]:
        lines.append(f"Repeat   {_REPEAT[origin['reproducibility']]}")
    for line in lines:
        typer.echo(indent + line)
    for item in origin["inputs"]:
        version = item["version"]
        typer.echo(f"{indent}Input    version {version['id']}")
        typer.echo(f"{indent}         content {version['content_hash']}")
        typer.echo(f"{indent}         {version['attribution']}")
        _origin(item["provenance"], indent + "    ")


_REPEAT = {
    Reproducibility.STORED: "exactly, because everything it read is still stored",
    Reproducibility.DOWNLOAD_AGAIN: "only if the provider still delivers the same files",
}


def _describe(run: dict[str, Any]) -> str:
    parameters = (f"{name}={value}" for name, value in sorted(run["parameters"].items()))
    return " ".join([run["kind"], *parameters])
