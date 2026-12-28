"""Analyses: from a request to a stored result, and back again to check it."""

from collections.abc import Iterator, Mapping, Sequence
from datetime import date
from itertools import pairwise
from typing import Any
from uuid import UUID

import pyarrow as pa
import sqlalchemy as sa

from terrascope.analytics.correlation import CorrelationInputs
from terrascope.analytics.operations import OPERATIONS, Inputs
from terrascope.analytics.repeat import Repetition, compare_results
from terrascope.analytics.study import (
    ChangeInputs,
    PanelInputs,
    Study,
    StudyResult,
    list_needs,
)
from terrascope.domain.errors import MissingDataError, NotFoundError, RunConflictError
from terrascope.domain.geography import Point, has_moved
from terrascope.domain.lifecycle import RunStatus
from terrascope.domain.periods import DatePeriod
from terrascope.services.execution import Checkpoint
from terrascope.services.panel import read_panel
from terrascope.storage import queue, runs
from terrascope.storage.schema import run
from terrascope.storage.versions import VersionStore

KIND = "analysis"

WITH_RESULT = (RunStatus.SUCCEEDED, RunStatus.INSUFFICIENT_DATA)


class AnalysisService:
    """Runs registered operations on dataset versions."""

    def __init__(self, engine: sa.Engine, versions: VersionStore) -> None:
        self._engine = engine
        self._versions = versions

    def submit(self, inputs: Inputs, idempotency_key: str | None = None) -> UUID:
        """Queue an analysis, and record which versions it uses.

        An analysis of a panel uses the newest version of each station. They are chosen now and
        not when the run starts, so data that arrives in between cannot change what it reads.

        Raises:
            NotFoundError: If a version or the panel does not exist.
            VersionUnavailableError: If a version is not ready.
            MissingDataError: If a station of the panel has not been retrieved.
            RunConflictError: If the idempotency key belongs to a different request.
            QueueFullError: If too many runs are unfinished.
        """
        parameters = inputs.model_dump(mode="json")
        with self._engine.begin() as connection:
            run_id, created = runs.create_run(connection, KIND, parameters, idempotency_key)
            if created:
                runs.require_capacity(connection)
                if isinstance(inputs, PanelInputs):
                    versions = _find_versions(connection, inputs)
                else:
                    versions = inputs.versions()
                self._start(connection, run_id, versions)
        return run_id

    def repeat(self, run_id: UUID) -> UUID:
        """Queue the same calculation on the same versions again.

        Raises:
            NotFoundError: If the run does not exist.
            RunConflictError: If the run is not an analysis with a result.
            VersionUnavailableError: If a version is no longer ready.
        """
        with self._engine.begin() as connection:
            original = _read(connection, run_id)
            if original.kind != KIND or original.status not in WITH_RESULT:
                raise RunConflictError(f"run {run_id} is not an analysis with a result")
            runs.require_capacity(connection)
            again, _ = runs.create_run(connection, KIND, original.parameters, parent_id=run_id)
            self._start(connection, again, runs.inputs_of(connection, run_id))
        return again

    def compare(self, run_id: UUID) -> Repetition:
        """Compare a repeated run with its original, value by value.

        Raises:
            NotFoundError: If the run does not exist.
            RunConflictError: If the run repeats no other run, or has no result yet.
        """
        with self._engine.connect() as connection:
            repeated = _read(connection, run_id)
            if repeated.parent_id is None:
                raise RunConflictError(f"run {run_id} does not repeat another run")
            if repeated.status not in WITH_RESULT:
                raise RunConflictError(f"run {run_id} is {repeated.status} and has no result")
            original = _read(connection, repeated.parent_id)
        return compare_results(original.result, repeated.result)

    def attributions(self, run_id: UUID) -> list[str]:
        """Return how the sources of an analysis must be named."""
        with self._engine.connect() as connection:
            return runs.attributions_of(connection, run_id)

    def study(self, run_id: UUID) -> Study:
        """Return a finished study of a regional change, for its report.

        Raises:
            NotFoundError: If the run does not exist.
            RunConflictError: If it is no such study, or has no result yet.
        """
        with self._engine.connect() as connection:
            row = _read(connection, run_id)
            if row.parameters.get("operation") != "regional_change":
                raise RunConflictError(f"run {run_id} is not a study of a regional change")
            if row.status not in WITH_RESULT:
                raise RunConflictError(f"run {run_id} is {row.status} and has no result")
            inputs = ChangeInputs.model_validate(row.parameters)
            return Study(
                run_id=run_id,
                inputs=inputs,
                panel=read_panel(connection, inputs.panel_id),
                result=StudyResult.model_validate(row.result),
                attributions=runs.attributions_of(connection, run_id),
            )

    def _start(self, connection: sa.Connection, run_id: UUID, versions: Mapping[str, UUID]) -> None:
        for role, version_id in versions.items():
            runs.add_input(connection, run_id, role, version_id)
        queue.dispatch(connection, run_id)

    def perform(
        self, attempt: runs.Attempt, parameters: dict[str, Any], checkpoint: Checkpoint
    ) -> None:
        """Perform one attempt of a run and store its result."""
        operation = OPERATIONS[parameters["operation"]]
        inputs = operation.inputs.model_validate(parameters)
        with self._engine.connect() as connection:
            versions = runs.inputs_of(connection, attempt.run_id)
            panel = None
            if isinstance(inputs, PanelInputs):
                panel = read_panel(connection, inputs.panel_id)
        tables = _Tables(self._versions, versions, checkpoint)
        if panel is None:
            result = operation.calculate(inputs, tables)
        else:
            result = operation.calculate(inputs, tables, panel)
        warnings = [*result.warnings, *self._find_warnings(inputs, versions)]
        document = result.model_copy(update={"warnings": warnings}).model_dump(mode="json")
        status = RunStatus.SUCCEEDED if result.reason is None else RunStatus.INSUFFICIENT_DATA
        with self._engine.begin() as connection:
            runs.require_current(connection, attempt)
            runs.complete(connection, attempt, status, document)

    def _find_warnings(self, inputs: Any, versions: Mapping[str, UUID]) -> list[str]:
        period = DatePeriod(inputs.start, inputs.end)
        if isinstance(inputs, PanelInputs):
            # Only the stations of the panel decide the main estimate.
            with self._engine.connect() as connection:
                panel = read_panel(connection, inputs.panel_id)
            summaries = [
                self._versions.summary(versions[f"station:{member.location_id}"])
                for member in panel.members
            ]
            return summarise_changes(inputs.variables, period, summaries)
        warnings: list[str] = []
        for role, version_id in versions.items():
            variable = (
                getattr(inputs, role).variable
                if isinstance(inputs, CorrelationInputs)
                else inputs.variable
            )
            warnings += find_warnings(variable, period, self._versions.summary(version_id))
        return list(dict.fromkeys(warnings))


class _Tables(Mapping[str, pa.Table]):
    """Reads a version only when the calculation asks for it.

    All versions of a panel together need more memory than the worker has.
    """

    def __init__(
        self, store: VersionStore, versions: Mapping[str, UUID], checkpoint: Checkpoint
    ) -> None:
        self._store = store
        self._versions = versions
        self._checkpoint = checkpoint

    def __getitem__(self, role: str) -> pa.Table:
        version_id = self._versions[role]
        self._checkpoint()
        return self._store.read(version_id)

    def __iter__(self) -> Iterator[str]:
        return iter(self._versions)

    def __len__(self) -> int:
        return len(self._versions)

    def __contains__(self, role: object) -> bool:
        return role in self._versions


def _read(connection: sa.Connection, run_id: UUID) -> sa.Row[Any]:
    row = connection.execute(sa.select(run).where(run.c.id == run_id)).one_or_none()
    if row is None:
        raise NotFoundError(f"run {run_id} does not exist")
    return row


def _find_versions(connection: sa.Connection, inputs: PanelInputs) -> dict[str, UUID]:
    """Choose the newest version of each station and source that covers the needed period."""
    needs = list(list_needs(inputs, read_panel(connection, inputs.panel_id)))
    versions = {}
    absent = []
    for need in needs:
        version_id = runs.find_version(
            connection, need.dataset_id, need.location_id, need.point, need.period
        )
        if version_id is not None:
            versions[need.role] = version_id
        elif need.required:
            absent.append(need)
    if absent:
        required = sum(need.required for need in needs)
        first = absent[0]
        raise MissingDataError(
            f"{len(absent)} of the {required} stations of the panel have no {first.dataset_id}"
            f" data from {first.period.start} to {first.period.end}, such as {first.location_id}."
            f" Retrieve them with: panel ingest {inputs.panel_id} {first.dataset_id}"
            f" {first.period.start} {first.period.end}"
        )
    return versions


def find_warnings(variable: str, period: DatePeriod, summary: Mapping[str, Any]) -> list[str]:
    """Name the changes at the station that could look like a change of the environment."""
    return [
        f"The provider changed how it determines {variable} on {day}."
        for day in _find_method_changes(variable, period, summary)
    ] + [f"The station moved on {day}." for day in _find_moves(period, summary)]


def summarise_changes(
    variables: Sequence[str], period: DatePeriod, summaries: Sequence[Mapping[str, Any]]
) -> list[str]:
    """Count the stations of a panel at which something other than the environment changed."""
    warnings = []
    for variable in variables:
        changed = sum(bool(_find_method_changes(variable, period, item)) for item in summaries)
        if changed:
            warnings.append(
                f"The provider changed how it determines {variable} at {changed} of"
                f" {len(summaries)} stations within the period."
            )
    if moved := sum(bool(_find_moves(period, item)) for item in summaries):
        warnings.append(f"{moved} of {len(summaries)} stations moved within the period.")
    return warnings


def _find_moves(period: DatePeriod, summary: Mapping[str, Any]) -> list[date]:
    places = sorted(
        (
            date.fromisoformat(record["first_day"]),
            Point(record["latitude"], record["longitude"]),
            record["elevation_m"],
        )
        for source in summary.get("sources", [])
        for record in source["location_history"]
    )
    return sorted(
        {
            day
            for (_, before, low), (day, after, high) in pairwise(places)
            if has_moved(before, after, high - low) and period.start < day < period.end
        }
    )


def _find_method_changes(
    variable: str, period: DatePeriod, summary: Mapping[str, Any]
) -> list[date]:
    """Find the days within the period on which another method started."""
    regimes = sorted(
        (date.fromisoformat(record["first_day"]), record["method"])
        for source in summary.get("sources", [])
        for record in source["regimes"]
        if record["variable"] == variable
    )
    return sorted(
        {
            day
            for (_, before), (day, after) in pairwise(regimes)
            if before != after and period.start < day < period.end
        }
    )
