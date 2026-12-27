"""Analyses: from a request to a stored result."""

from collections.abc import Mapping, Sequence
from datetime import date
from itertools import pairwise
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from terrascope.analytics.operations import OPERATIONS, Inputs
from terrascope.domain.lifecycle import RunStatus
from terrascope.services.execution import Checkpoint
from terrascope.storage import queue, runs
from terrascope.storage.versions import VersionStore

KIND = "analysis"
OBSERVATIONS = "observations"
"""Role of the dataset version that an operation reads."""


class AnalysisService:
    """Runs registered operations on dataset versions."""

    def __init__(self, engine: sa.Engine, versions: VersionStore) -> None:
        self._engine = engine
        self._versions = versions

    def submit(self, inputs: Inputs, idempotency_key: str | None = None) -> UUID:
        """Queue an analysis, and record which version it uses.

        Raises:
            NotFoundError: If the version does not exist.
            VersionUnavailableError: If the version is not ready.
            RunConflictError: If the idempotency key belongs to a different request.
            QueueFullError: If too many runs are unfinished.
        """
        parameters = inputs.model_dump(mode="json")
        with self._engine.begin() as connection:
            run_id, created = runs.create_run(connection, KIND, parameters, idempotency_key)
            if created:
                runs.require_capacity(connection)
                runs.add_input(connection, run_id, OBSERVATIONS, inputs.version_id)
                queue.dispatch(connection, run_id)
        return run_id

    def perform(
        self, attempt: runs.Attempt, parameters: dict[str, Any], checkpoint: Checkpoint
    ) -> None:
        """Perform one attempt of a run and store its result."""
        operation = OPERATIONS[parameters["operation"]]
        inputs = operation.inputs.model_validate(parameters)
        observations = self._versions.read(inputs.version_id)
        checkpoint()
        result = operation.calculate(inputs, observations)
        summary = self._versions.summary(inputs.version_id)
        warnings = result.warnings + find_warnings(inputs, summary)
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
    places = [
        (record, (record["latitude"], record["longitude"], record["elevation_m"]))
        for source in sources
        for record in source["location_history"]
    ]
    return [
        f"The provider changed how it determines {inputs.variable} on {day}."
        for day in _changes(regimes, inputs)
    ] + [f"The station moved on {day}." for day in _changes(places, inputs)]


def _changes(records: Sequence[tuple[dict[str, Any], object]], inputs: Inputs) -> list[date]:
    """Find the days within the period on which a property took a new value."""
    first_days = sorted((date.fromisoformat(r["first_day"]), str(p)) for r, p in records)
    changed = {
        day
        for (_, before), (day, after) in pairwise(first_days)
        if before != after and inputs.start < day < inputs.end
    }
    return sorted(changed)
