"""The ``terrascope`` command."""

import logging
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from typing import Annotated, Any
from uuid import UUID

import typer
import uvicorn
from pydantic import ValidationError

from terrascope import worker as worker_process
from terrascope.analytics.change import TrendInputs
from terrascope.analytics.compare import CompareInputs
from terrascope.analytics.correlation import CorrelationInputs, Series
from terrascope.analytics.describe import SeasonalInputs, StatisticsInputs
from terrascope.analytics.mean import MeanInputs
from terrascope.analytics.operations import Inputs
from terrascope.analytics.panel import Criteria
from terrascope.analytics.study import AnomalyInputs, ChangeInputs
from terrascope.api.app import create_app
from terrascope.assistant.state import RESTING, Status
from terrascope.config import Settings
from terrascope.domain.errors import NotFoundError, TerraScopeError
from terrascope.domain.geography import Point
from terrascope.domain.lifecycle import FINAL_RUN_STATUSES, RunStatus
from terrascope.domain.observations import Quality
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN
from terrascope.evaluation.measure import ScenarioRecord, evaluate
from terrascope.mcp.server import serve
from terrascope.providers.base import RetrievalRequest
from terrascope.reports.panel import render_panel
from terrascope.reports.study import render_study
from terrascope.services import execution
from terrascope.services.assistant import Conversation
from terrascope.services.provenance import Reproducibility
from terrascope.services.system import System, http_client, language_model, open_system
from terrascope.storage.database import DatabaseUnavailableError, create_engine, upgrade
from terrascope.storage.reconcile import Reconciler

app = typer.Typer(
    help="Environmental observations with their provenance.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
runs = typer.Typer(help="Show and cancel runs.", no_args_is_help=True)
app.add_typer(runs, name="runs")
panel = typer.Typer(help="Choose a panel of stations and retrieve it.", no_args_is_help=True)
app.add_typer(panel, name="panel")

Day = Annotated[datetime, typer.Argument(formats=["%Y-%m-%d"])]
End = Annotated[datetime, typer.Argument(formats=["%Y-%m-%d"], help="Not included")]
Wait = Annotated[bool, typer.Option(help="Wait for the result. Needs a worker")]
Dataset = Annotated[str, typer.Argument(help="dwd-daily-kl or era5-hourly")]
Panel = Annotated[UUID, typer.Argument(help="ID of the run that chose the panel")]

STATIONS = "dwd-daily-kl"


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
            system.close()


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
def mcp() -> None:
    """Offer the calculations to another program (MCP). That program starts this command."""
    # Standard output belongs to the protocol, so everything else goes to standard error.
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    with _system() as system:
        serve(system)


@app.command()
def demo() -> None:
    """Show the main features with one real station. Needs a worker and about a minute."""
    with _system() as system:
        _demo(system)


@app.command()
def ingest(
    station: Annotated[str, typer.Argument(help="Station such as 03164, or state such as DE-HE")],
    start: Day,
    end: End,
    dataset: Annotated[
        str, typer.Option(help="dwd-daily-kl, era5-hourly, modis-ndvi-16day or viirs-ndvi-16day")
    ] = STATIONS,
    latitude: Annotated[float | None, typer.Option(help="Only for era5-hourly")] = None,
    longitude: Annotated[float | None, typer.Option(help="Only for era5-hourly")] = None,
    wait: Wait = True,
) -> None:
    """Store the observations of one place as a dataset version."""
    with _system() as system:
        point = None
        if latitude is not None and longitude is not None:
            point = Point(latitude, longitude)
        request = RetrievalRequest(station, DatePeriod(start.date(), end.date()), point)
        run_id = system.ingestion.submit(dataset, request)
        typer.echo(f"Run      {run_id}")
        if wait and _follow(system, run_id) != RunStatus.SUCCEEDED:
            raise typer.Exit(1)


@app.command()
def mean(
    version: Annotated[UUID, typer.Argument(help="ID of a dataset version")],
    station: Annotated[str, typer.Argument(help="DWD station ID, such as 03164")],
    start: Day,
    end: End,
    variable: str = AIR_TEMPERATURE_MEAN.name,
    wait: Wait = True,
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
        _analyse(system, inputs, wait)


@app.command()
def compare(
    station_version: Annotated[UUID, typer.Argument(help="Version with daily station values")],
    other_version: Annotated[UUID, typer.Argument(help="Version with hourly values")],
    station: Annotated[str, typer.Argument(help="DWD station ID, such as 03164")],
    start: Day,
    end: End,
    variable: str = AIR_TEMPERATURE_MEAN.name,
    wait: Wait = True,
) -> None:
    """Compare an hourly source with a station over the station's measurement windows."""
    with _system() as system:
        inputs = CompareInputs(
            station_version_id=station_version,
            other_version_id=other_version,
            location_id=station,
            variable=variable,
            start=start.date(),
            end=end.date(),
        )
        _analyse(system, inputs, wait)


Version = Annotated[UUID, typer.Argument(help="ID of a dataset version with daily values")]
Station = Annotated[str, typer.Argument(help="DWD station ID, such as 03164")]
First = Annotated[datetime, typer.Option(formats=["%Y-%m-%d"], help="First day")]
Last = Annotated[datetime, typer.Option(formats=["%Y-%m-%d"], help="Day after the last day")]


@app.command()
def statistics(
    version: Version,
    station: Station,
    start: Day,
    end: End,
    variable: str = AIR_TEMPERATURE_MEAN.name,
    wait: Wait = True,
) -> None:
    """Describe the daily values of one station, and the uncertainty of their mean."""
    with _system() as system:
        inputs = StatisticsInputs(
            version_id=version,
            location_id=station,
            variable=variable,
            start=start.date(),
            end=end.date(),
        )
        _analyse(system, inputs, wait)


@app.command()
def seasons(
    version: Version,
    station: Station,
    start: Day,
    end: End,
    variable: str = AIR_TEMPERATURE_MEAN.name,
    wait: Wait = True,
) -> None:
    """Show the usual value of each month and season at one station."""
    with _system() as system:
        inputs = SeasonalInputs(
            version_id=version,
            location_id=station,
            variable=variable,
            start=start.date(),
            end=end.date(),
        )
        _analyse(system, inputs, wait)


@app.command()
def trend(
    version: Version,
    station: Station,
    start: Day,
    end: End,
    variable: str = AIR_TEMPERATURE_MEAN.name,
    wait: Wait = True,
) -> None:
    """Estimate the observed change at one station, with its uncertainty."""
    with _system() as system:
        inputs = TrendInputs(
            version_id=version,
            location_id=station,
            variable=variable,
            start=start.date(),
            end=end.date(),
        )
        _analyse(system, inputs, wait)


@app.command()
def correlate(
    first_version: Version,
    first_station: Station,
    second_version: Version,
    second_station: Station,
    start: Day,
    end: End,
    first_variable: str = AIR_TEMPERATURE_MEAN.name,
    second_variable: str = AIR_TEMPERATURE_MEAN.name,
    max_lag: Annotated[int, typer.Option(help="Largest shift in months")] = 0,
    wait: Wait = True,
) -> None:
    """Correlate two monthly series after removing the seasons."""
    with _system() as system:
        inputs = CorrelationInputs(
            first=Series(
                version_id=first_version, location_id=first_station, variable=first_variable
            ),
            second=Series(
                version_id=second_version, location_id=second_station, variable=second_variable
            ),
            start=start.date(),
            end=end.date(),
            max_lag=max_lag,
        )
        _analyse(system, inputs, wait)


@app.command()
def anomalies(
    panel_id: Panel,
    start: First = datetime(2015, 1, 1),
    end: Last = datetime(2026, 1, 1),
    wait: Wait = True,
) -> None:
    """Find unusual months at the stations of a panel, and weigh the evidence for each."""
    with _system() as system:
        inputs = AnomalyInputs(panel_id=panel_id, start=start.date(), end=end.date())
        _analyse(system, inputs, wait)


@app.command()
def study(
    panel_id: Panel,
    start: First = datetime(2015, 1, 1),
    end: Last = datetime(2026, 1, 1),
    wait: Wait = True,
) -> None:
    """Estimate the change over a panel, and test how much the answer depends on choices."""
    with _system() as system:
        inputs = ChangeInputs(panel_id=panel_id, start=start.date(), end=end.date())
        _analyse(system, inputs, wait)


@app.command()
def ask(
    question: Annotated[str, typer.Argument(help="Such as: Did it get warmer in Germany?")],
    session: Annotated[UUID | None, typer.Option(help="Continue this conversation")] = None,
) -> None:
    """Ask the assistant in plain language. Needs a worker."""
    with _system() as system:
        while True:
            session = system.assistant.ask(question, session)
            conversation = _wait_for_reply(system, session)
            typer.echo(f"\n{conversation.state.messages[-1].text}\n")
            if conversation.status is not Status.WAITING or not sys.stdin.isatty():
                break
            question = typer.prompt("You")
        for step in conversation.state.steps:
            typer.echo(f"Run      {step.run_id}  {step.title}")
        for run_id in conversation.state.answer.reports if conversation.state.answer else []:
            typer.echo(f"Report   http://localhost:8000/api/v1/runs/{run_id}/report")
        typer.echo(f"Session  {session}")
        if conversation.status is Status.FAILED:
            raise typer.Exit(1)


def _wait_for_reply(system: System, session: UUID) -> Conversation:
    """Print each change of status, and each problem, until the user is next."""
    shown = None
    problems = 0
    while True:
        conversation = system.assistant.conversation(session)
        attempts = system.catalogue.run(conversation.run_id)["attempts"]
        failed = [item["error"] for item in attempts if item["outcome"] == "failed"]
        for error in failed[problems:]:
            typer.echo(f"... {error}", err=True)
        problems = len(failed)
        if conversation.status in RESTING:
            return conversation
        if conversation.status != shown:
            shown = conversation.status
            typer.echo(f"... {shown}", err=True)
        time.sleep(0.5)


@app.command("evaluate")
def evaluate_assistant(
    rules: Annotated[bool, typer.Option("--rules", help="Without the language model")] = False,
    held_out: Annotated[
        bool, typer.Option("--held-out", help="The scenarios kept back from the development")
    ] = False,
    repeat: Annotated[int, typer.Option(min=1, max=10, help="Times to play each one")] = 1,
    only: Annotated[str | None, typer.Option(help="Only IDs that start like this")] = None,
    details: Annotated[bool, typer.Option("--details", help="Print everything as JSON")] = False,
) -> None:
    """Measure how often the assistant is right, with synthetic weather. Uses the language model."""
    with _errors():
        model = None if rules else language_model(Settings())
        if model is None and not rules:
            raise ValueError("no language model is configured. Use --rules, or see .env.example")
        try:
            measured = evaluate(
                model, held_out=held_out, repetitions=repeat, only=only, report=_show_scenario
            )
        finally:
            if model is not None:
                model.close()
    if details:
        typer.echo(measured.model_dump_json(indent=2))
        return
    typer.echo(f"Reader   {measured.reader}, {measured.scenarios} scenarios, {repeat} times each")
    for share in measured.shares:
        if share.low is None or share.high is None:
            typer.echo(f"{share.name:<28} not measured")
            continue
        typer.echo(
            f"{share.name:<28} {share.hits:>3} of {share.total:<3} {share.hits / share.total:>6.1%}"
            f"  (95% interval {share.low:.0%} to {share.high:.0%})  {share.target}"
        )
    typer.echo(
        f"Calls    {measured.model_calls}, {measured.unusable_replies} unusable,"
        f" {measured.input_tokens} tokens in, {measured.output_tokens} out,"
        f" {measured.seconds:.0f} s"
    )
    for name in measured.unstable:
        typer.echo(f"Unstable {name}")


def _show_scenario(record: ScenarioRecord) -> None:
    typer.echo(f"{'right' if record.right else 'WRONG'}  {record.id}", err=True)


@app.command()
def report(run_id: Annotated[UUID, typer.Argument(help="ID of a finished study")]) -> None:
    """Print the report of a study as an HTML page. The API shows the same page."""
    with _system() as system:
        typer.echo(render_study(system.analysis.study(run_id)))


@app.command()
def rerun(run_id: Annotated[UUID, typer.Argument(help="ID of a finished analysis")]) -> None:
    """Repeat an analysis on the same data, and compare the results. Needs a worker."""
    with _system() as system:
        again = system.analysis.repeat(run_id)
        typer.echo(f"Run      {again}")
        _follow(system, again)
        _compare_runs(system, again)


def _quality(system: System, version: UUID) -> None:
    report = system.quality.report(version)
    typer.echo(f"Period   {report.start:%Y-%m-%d} to {report.end:%Y-%m-%d}, not included")
    for item in report.variables:
        typer.echo(f"\n{item.variable} at {item.location_id}")
        typer.echo(
            f"  {item.with_value} of {item.expected} values ({item.completeness:.1%}),"
            f" {item.missing} missing, {item.absent} absent"
        )
        if rejected := item.by_quality.get(Quality.REJECTED):
            typer.echo(f"  {rejected} rejected, which no calculation uses")
        if item.longest_gap:
            begin = item.longest_gap.start
            typer.echo(
                f"  {item.gaps} gaps, the longest from {begin:%Y-%m-%d} with"
                f" {item.longest_gap.intervals} values"
            )
        typer.echo(
            f"  {item.duplicates} duplicates, {item.out_of_range} out of range,"
            f" {item.repeated} in long repetitions, {item.outside_period} outside the period"
        )
    typer.echo("\nNothing was changed. The findings are not proof that a value is wrong.")


def _compare_runs(system: System, again: UUID) -> None:
    """Print how a repeated run differs from the first one, and fail if it does."""
    result = system.analysis.compare(again)
    typer.echo(
        f"Compared {result.values_compared} values, {result.values_different} differ,"
        f" largest relative difference {result.largest_difference:.1e}"
    )
    typer.echo("Same     yes" if result.matches else "Same     no")
    for path in result.examples:
        typer.echo(f"Differs  {path}")
    if not result.matches:
        raise typer.Exit(1)


@app.command()
def versions(
    dataset: Dataset,
    station: Annotated[str | None, typer.Option(help="Only this station")] = None,
    limit: Annotated[int, typer.Option(min=1, max=100)] = 20,
) -> None:
    """Show the newest versions of a dataset."""
    with _system() as system:
        for version in system.catalogue.versions(dataset, limit, location_id=station).items:
            first, last = version["first_interval_start"], version["last_interval_end"]
            typer.echo(
                f"{version['id']}  {version['location_id']}  {version['row_count']:>8} rows"
                f"  {first:%Y-%m-%d} to {last:%Y-%m-%d}"
            )


@app.command()
def quality(version: Annotated[UUID, typer.Argument(help="ID of a dataset version")]) -> None:
    """Examine a dataset version for gaps, duplicates and implausible values."""
    with _system() as system:
        _quality(system, version)


@panel.command("select")
def select_panel(
    size: Annotated[int, typer.Option(min=16, max=200, help="Number of stations")] = 48,
    wait: Wait = True,
) -> None:
    """Choose the stations. The first time, this downloads about 220 MB from DWD."""
    with _system() as system:
        run_id = system.panel.submit(Criteria(size=size))
        typer.echo(f"Panel    {run_id}")
        if wait and _follow(system, run_id) != RunStatus.SUCCEEDED:
            raise typer.Exit(1)


@panel.command("report")
def report_panel(panel_id: Panel) -> None:
    """Print the report of a panel as an HTML page. Add > panel.html to save it."""
    with _system() as system:
        typer.echo(render_panel(panel_id, system.panel.result(panel_id)))


@panel.command("ingest")
def ingest_panel(
    panel_id: Panel,
    dataset: Dataset,
    start: Day,
    end: End,
    candidates: Annotated[
        bool, typer.Option("--candidates", help="Also the suitable stations that were not chosen")
    ] = False,
) -> None:
    """Retrieve all stations of a panel. Repeat it to retry the stations that failed."""
    with _system() as system:
        period = DatePeriod(start.date(), end.date())
        system.panel.ingest(panel_id, dataset, period, candidates=candidates)
        _progress(system, panel_id)


@panel.command("status")
def show_panel(panel_id: Panel) -> None:
    """Show how many stations have been retrieved."""
    with _system() as system:
        system.panel.result(panel_id)
        _progress(system, panel_id)


def _progress(system: System, panel_id: UUID) -> None:
    for item in system.catalogue.progress(panel_id):
        typer.echo(
            f"{item['dataset_id']:<13} {item['start']} to {item['end']}"
            f"  {item['status']:<10} {item['stations']:>3} stations"
        )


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


DEMO_STATION = "03987"


def _demo(system: System) -> None:
    """Perform the usual commands one after the other, and print each before its result."""

    def finish(run_id: UUID) -> UUID:
        if _follow(system, run_id, time.sleep) != RunStatus.SUCCEEDED:
            raise typer.Exit(1)
        return run_id

    normal, period = "1991-01-01 2026-01-01", "2015-01-01 2026-01-01"
    _step(1, "Download 35 years of weather in Potsdam from DWD", f"ingest {DEMO_STATION} {normal}")
    days = DatePeriod(date(1991, 1, 1), date(2026, 1, 1))
    ingested = finish(system.ingestion.submit(STATIONS, RetrievalRequest(DEMO_STATION, days)))
    version: UUID = system.catalogue.run(ingested)["output_version_id"]

    _step(2, "Look for gaps and implausible values", f"quality {version}")
    _quality(system, version)

    _step(3, "Did it get warmer from 2015 to 2025?", f"trend {version} {DEMO_STATION} {period}")
    inputs = TrendInputs(
        version_id=version,
        location_id=DEMO_STATION,
        variable=AIR_TEMPERATURE_MEAN.name,
        start=date(2015, 1, 1),
        end=date(2026, 1, 1),
    )
    trend_run = finish(system.analysis.submit(inputs))

    _step(4, "Repeat it. Is the result the same?", f"rerun {trend_run}")
    again = finish(system.analysis.repeat(trend_run))
    _compare_runs(system, again)

    _step(5, "Where does the number come from?", f"provenance {trend_run}")
    _origin(system.provenance.of_run(trend_run))

    question = f"What was the average temperature at station {DEMO_STATION} from 2015 to 2025?"
    _step(6, "Ask in plain language", f'ask "{question}"')
    conversation = _wait_for_reply(system, system.assistant.ask(question))
    typer.echo(conversation.state.messages[-1].text)
    if conversation.status is not Status.COMPLETED:
        raise typer.Exit(1)
    typer.echo("\nThe demo is finished. The API is described at http://localhost:8000/docs.")


def _step(number: int, title: str, command: str) -> None:
    typer.echo(f"\n{number}. {title}\n$ terrascope {command}")


def _analyse(system: System, inputs: Inputs, wait: bool) -> None:
    run_id = system.analysis.submit(inputs)
    typer.echo(f"Run      {run_id}")
    if wait and _follow(system, run_id) != RunStatus.SUCCEEDED:
        raise typer.Exit(1)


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
        operation = run["parameters"].get("operation")
        (_SHOW[operation] if operation else _panel)(run["result"])
        if operation == "regional_change":
            typer.echo(f"Report   http://localhost:8000/api/v1/runs/{run['id']}/report")
    if run["output_version_id"]:
        version = system.catalogue.version(run["output_version_id"])
        typer.echo(f"Version  {version['id']}")
        typer.echo(f"Rows     {version['row_count']}")
        typer.echo(version["attribution"])


def _mean(result: dict[str, Any]) -> None:
    if result["value"] is None:
        typer.echo(f"No value {result['reason']}")
    else:
        typer.echo(f"Value    {result['value']:.2f} {result['unit']}")
    typer.echo(
        f"Days     {result['days_used']} of {result['days_expected']} used,"
        f" {result['days_missing']} missing, {result['days_rejected']} rejected,"
        f" {result['days_absent']} absent"
    )
    _warn(result)


def _comparison(result: dict[str, Any]) -> None:
    unit = result["unit"]
    if result["reason"]:
        typer.echo(f"No value {result['reason']}")
    else:
        typer.echo(f"Station  {result['station_mean']:.2f} {unit} per day on average")
        typer.echo(f"Other    {result['other_mean']:.2f} {unit}")
        typer.echo(
            f"Differs  {result['mean_difference']:+.2f} {unit} on average,"
            f" {result['mean_absolute_difference']:.2f} {unit} on a typical day"
        )
    typer.echo(f"Days     {result['days_compared']} of {result['days_expected']} compared")
    typer.echo("Meaning  The sources share inputs, so agreement does not prove either right.")
    _warn(result)


def _statistics(result: dict[str, Any]) -> None:
    if result["reason"]:
        typer.echo(f"No value {result['reason']}")
        return
    unit = result["mean_unit"]
    typer.echo(f"Mean     {result['mean']:.2f} {unit}")
    typer.echo(f"Interval {result['mean_low']:.2f} to {result['mean_high']:.2f} {unit} (95%)")
    for name in ("lowest", "highest"):
        extreme = result[name]
        label = f"{name.capitalize():<8}"
        typer.echo(f"{label} {extreme['value']:.1f} {result['unit']} on {extreme['day']}")
    if result["wet_days_per_year"] is not None:
        typer.echo(f"Wet days {result['wet_days_per_year']:.0f} per year with at least 1 mm")
    typer.echo(f"Days     {result['days_used']} of {result['days_expected']} used")
    _warn(result)


def _seasons(result: dict[str, Any]) -> None:
    if result["reason"]:
        typer.echo(f"No value {result['reason']}")
    for part in (*result["months"], *result["seasons"]):
        value = "no value"
        if part["mean"] is not None:
            digits = _digits(result["unit"], 1)
            value = (
                f"{part['mean']:7.{digits}f} {result['unit']},"
                f" between years ±{part['spread']:.{digits}f}"
            )
        typer.echo(f"{part['name'].capitalize():<10}{value}")
    _warn(result)


def _trend(result: dict[str, Any]) -> None:
    if result["reason"]:
        typer.echo(f"No value {result['reason']}")
    else:
        unit = result["unit"]
        digits = _digits(unit, 2)
        typer.echo(f"Change   {result['change']:+.{digits}f} {unit} over the period")
        low, high = (f"{result[name]:+.{digits}f}" for name in ("change_low", "change_high"))
        typer.echo(f"Interval {low} to {high} {unit} (95%)")
        if (spread := result["interannual_spread"]) is not None:
            typer.echo(f"Years    differ by {spread:.{digits}f} {unit} from the line")
        if not result["distinguishable_from_zero"]:
            typer.echo("Meaning  The interval includes zero, so this is no clear change.")
        if result["period_class"] == "short_period":
            typer.echo("Meaning  An observed change over a short period, not one of the climate.")
    months = f"{result['months_used']} of {result['months_expected']}"
    typer.echo(f"Months   {months} used, {result['months_per_year']} in a year")
    _warn(result)


def _correlation(result: dict[str, Any]) -> None:
    if result["reason"]:
        typer.echo(f"No value {result['reason']}")
    for item in result["coefficients"]:
        typer.echo(
            f"Shift {item['lag_months']:>2} {item['pearson']:+.2f}, interval"
            f" {item['pearson_low']:+.2f} to {item['pearson_high']:+.2f},"
            f" by ranks {item['spearman']:+.2f}"
        )
    typer.echo("Meaning  An association. It does not show what causes what.")
    _warn(result)


def _anomalies(result: dict[str, Any]) -> None:
    for item in result["anomalies"]:
        digits = _digits(item["unit"], 1)
        typer.echo(
            f"{item['month'][:7]}  {item['location_id']}"
            f"  {item['value']:7.{digits}f} {item['unit']},"
            f" usually {item['usual']:.{digits}f}  {item['label']}"
        )
    typer.echo(f"Unusual  {len(result['anomalies'])} of {result['months_examined']} station months")
    _warn(result)


def _study(result: dict[str, Any]) -> None:
    for finding in result["findings"]:
        change, sensitivity = finding["change"], finding["sensitivity"]
        typer.echo(f"\n{finding['variable']}")
        _trend({**change, "warnings": []})
        if sensitivity:
            typer.echo(f"Verdict  {sensitivity['verdict']}")
            for item in sensitivity["comparisons"]:
                outcome = item["reason"] or f"{item['agreeing']} of {item['tested']} agree"
                typer.echo(f"         {item['choice']}: {outcome}")
        typer.echo(f"Unusual  {len(finding['anomalies'])} station months")
    typer.echo()
    _warn(result)


def _digits(unit: str, usual: int) -> int:
    """Return the decimals to show. An index from 0 to 1 needs more than a temperature."""
    return 3 if unit == "1" else usual


def _warn(result: dict[str, Any]) -> None:
    for warning in result["warnings"]:
        typer.echo(f"Warning  {warning}")


_SHOW = {
    "mean": _mean,
    "compare": _comparison,
    "statistics": _statistics,
    "seasonal_cycle": _seasons,
    "trend_analysis": _trend,
    "correlation": _correlation,
    "anomalies": _anomalies,
    "regional_change": _study,
}


def _panel(result: dict[str, Any]) -> None:
    rejected = sum(bool(station["rejected_because"]) for station in result["stations"])
    typer.echo(
        f"Chosen   {len(result['members'])} of {len(result['stations'])} active stations,"
        f" {rejected} fail the criteria"
    )
    _warn(result)


def _origin(origin: dict[str, Any], indent: str = "") -> None:
    """Print a provenance record, and below it that of each input."""
    run, software = origin["run"], origin["software"]
    lines = [f"Run      {run['id']} {run['status']}", f"Request  {_describe(run)}"]
    if software:
        source, python = software["source_hash"][:12], software["python"]
        lines.append(f"Software TerraScope {software['terrascope']}, source {source}")
        lines.append(f"         Python {python} on {software['system']} {software['machine']}")
    downloads = origin["downloads"]
    for download in downloads[:SHOWN_DOWNLOADS]:
        lines.append(f"Download {download['url']}")
        state = "stored" if download["stored"] else "no longer stored"
        lines.append(f"         {download['retrieved_at']:%Y-%m-%d %H:%M} UTC, {state}")
        lines.append(f"         SHA-256 {download['sha256']}")
    if len(downloads) > SHOWN_DOWNLOADS:
        lines.append(f"         and {len(downloads) - SHOWN_DOWNLOADS} more, listed by the API")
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


SHOWN_DOWNLOADS = 20

_REPEAT = {
    Reproducibility.STORED: "exactly, because everything it read is still stored",
    Reproducibility.DOWNLOAD_AGAIN: "only if the provider still delivers the same files",
}


def _describe(run: dict[str, Any]) -> str:
    parameters = (f"{name}={value}" for name, value in sorted(run["parameters"].items()))
    return " ".join([run["kind"], *parameters])
