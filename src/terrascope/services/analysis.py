"""Analyses: from a request to a stored result."""

from collections.abc import Mapping, Sequence
from datetime import date
from itertools import pairwise
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from terrascope.analytics.operations import OPERATIONS, Inputs
from terrascope.domain.geography import Point, has_moved
from terrascope.domain.lifecycle import RunStatus
from terrascope.services.execution import Checkpoint
from terrascope.storage import queue, runs
from terrascope.storage.versions import VersionStore

KIND = "analysis"


class AnalysisService:
    """Runs registered operations on dataset versions."""

    def __init__(self, engine: sa.Engine, versions: VersionStore) -> None:
        self._engine = engine
        self._versions = versions

    def submit(self, inputs: Inputs, idempotency_key: str | None = None) -> UUID:
        """Queue an analysis, and record which versions it uses.

        Raises:
            NotFoundError: If a version does not exist.
            VersionUnavailableError: If a version is not ready.
            RunConflictError: If the idempotency key belongs to a different request.
            QueueFullError: If too many runs are unfinished.
        """
        parameters = inputs.model_dump(mode="json")
        with self._engine.begin() as connection:
            run_id, created = runs.create_run(connection, KIND, parameters, idempotency_key)
            if created:
                runs.require_capacity(connection)
                for role, version_id in inputs.versions().items():
                    runs.add_input(connection, run_id, role, version_id)
                queue.dispatch(connection, run_id)
        return run_id

    def perform(
        self, attempt: runs.Attempt, parameters: dict[str, Any], checkpoint: Checkpoint
    ) -> None:
        """Perform one attempt of a run and store its result."""
        operation = OPERATIONS[parameters["operation"]]
        inputs = operation.inputs.model_validate(parameters)
        tables = {}
        for role, version_id in inputs.versions().items():
            tables[role] = self._versions.read(version_id)
            checkpoint()
        result = operation.calculate(inputs, tables)
        warnings = list(result.warnings)
        for version_id in inputs.versions().values():
            warnings += find_warnings(inputs, self._versions.summary(version_id))
        document = result.model_copy(update={"warnings": warnings}).model_dump(mode="json")
        status = RunStatus.SUCCEEDED if result.reason is None else RunStatus.INSUFFICIENT_DATA
        with self._engine.begin() as connection:
            runs.require_current(connection, attempt)
            runs.complete(connection, attempt, status, document)


def find_warnings(inputs: Inputs, summary: Mapping[str, Any]) -> list[str]:
    """Name the changes at the station that could look like a change of the environment."""
    sources = summary.get("sources", [])
    regimes = [
        (record, record["method"])
        for source in sources
        for record in source["regimes"]
        if record["variable"] == inputs.variable
    ]
    places = sorted(
        (
            date.fromisoformat(record["first_day"]),
            Point(record["latitude"], record["longitude"]),
            record["elevation_m"],
        )
        for source in sources
        for record in source["location_history"]
    )
    moves = {
        day
        for (_, before, low), (day, after, high) in pairwise(places)
        if has_moved(before, after, high - low) and inputs.start < day < inputs.end
    }
    return [
        f"The provider changed how it determines {inputs.variable} on {day}."
        for day in _changes(regimes, inputs)
    ] + [f"The station moved on {day}." for day in sorted(moves)]


def _changes(records: Sequence[tuple[dict[str, Any], str]], inputs: Inputs) -> list[date]:
    """Find the days within the period on which another method started."""
    first_days = sorted((date.fromisoformat(record["first_day"]), how) for record, how in records)
    changed = {
        day
        for (_, before), (day, after) in pairwise(first_days)
        if before != after and inputs.start < day < inputs.end
    }
    return sorted(changed)
