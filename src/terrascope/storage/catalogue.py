"""Read-only queries about datasets, versions and runs."""

import base64
import binascii
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on

from terrascope.domain.errors import NotFoundError
from terrascope.domain.lifecycle import FileState, RunStatus, VersionState
from terrascope.storage.schema import (
    dataset,
    dataset_version,
    raw_object,
    raw_retrieval,
    run,
    run_attempt,
    run_input,
    software,
    stored_file,
)

Record = dict[str, Any]


class InvalidCursorError(ValueError):
    """The cursor was not produced by this API."""


@dataclass(frozen=True, slots=True)
class Page:
    """Some records, newest first, and where the next page starts."""

    items: list[Record]
    next_cursor: str | None


class Catalogue:
    """Answers questions about what is stored and how it was made."""

    def __init__(self, engine: sa.Engine) -> None:
        self._engine = engine

    def datasets(self, variable: str | None = None) -> list[Record]:
        """List datasets with the extent of their ready versions, optionally for one variable."""
        ready = dataset_version.c.state == VersionState.READY
        query = (
            sa.select(
                dataset,
                sa.func.count(dataset_version.c.id).label("version_count"),
                sa.func.min(dataset_version.c.first_interval_start).label("first_interval_start"),
                sa.func.max(dataset_version.c.last_interval_end).label("last_interval_end"),
            )
            .outerjoin(dataset_version, (dataset_version.c.dataset_id == dataset.c.id) & ready)
            .group_by(dataset.c.id)
            .order_by(dataset.c.id)
        )
        if variable is not None:
            query = query.where(dataset.c.variables.contains([variable]))
        return self._all(query)

    def dataset(self, dataset_id: str) -> Record:
        """Return one dataset, or raise NotFoundError."""
        for record in self.datasets():
            if record["id"] == dataset_id:
                return record
        raise NotFoundError(f"dataset {dataset_id!r} does not exist")

    def versions(
        self,
        dataset_id: str,
        limit: int,
        cursor: str | None = None,
        location_id: str | None = None,
    ) -> Page:
        """List the ready versions of a dataset, optionally for one location."""
        self.dataset(dataset_id)
        query = (
            sa.select(*_VERSION)
            .select_from(_VERSION_TABLES)
            .where(
                dataset_version.c.dataset_id == dataset_id,
                dataset_version.c.state == VersionState.READY,
            )
        )
        if location_id is not None:
            query = query.where(_location_id == location_id)
        return self._page(query, dataset_version, limit, cursor)

    def version(self, version_id: UUID) -> Record:
        """Return one version in any state, with its summary and files."""
        query = sa.select(*_VERSION, dataset_version.c.summary).select_from(_VERSION_TABLES)
        record = self._one(query.where(dataset_version.c.id == version_id), f"version {version_id}")
        files = sa.select(
            stored_file.c.path, stored_file.c.state, stored_file.c.size_bytes, stored_file.c.sha256
        ).where(stored_file.c.version_id == version_id)
        return {**record, "files": self._all(files)}

    def runs(self, limit: int, cursor: str | None = None, status: RunStatus | None = None) -> Page:
        """List runs, optionally only those with one status."""
        query = sa.select(*_RUN)
        if status is not None:
            query = query.where(run.c.status == status)
        return self._page(query, run, limit, cursor)

    def run(self, run_id: UUID) -> Record:
        """Return one run with its result and all its attempts."""
        record = self._one(
            sa.select(*_RUN, run.c.result).where(run.c.id == run_id), f"run {run_id}"
        )
        attempts = (
            sa.select(
                run_attempt.c.number,
                run_attempt.c.started_at,
                run_attempt.c.ended_at,
                run_attempt.c.outcome,
                run_attempt.c.error,
            )
            .where(run_attempt.c.run_id == run_id)
            .order_by(run_attempt.c.number)
        )
        return {**record, "attempts": self._all(attempts)}

    def inputs(self, run_id: UUID) -> list[tuple[str, UUID]]:
        """Return the role and ID of each version that a run reads."""
        query = sa.select(run_input).where(run_input.c.run_id == run_id).order_by(run_input.c.role)
        return [(record["role"], record["version_id"]) for record in self._all(query)]

    def downloads(self, run_id: UUID) -> list[Record]:
        """Return what a run downloaded from its provider."""
        query = (
            sa.select(
                raw_retrieval.c.url,
                raw_retrieval.c.role,
                raw_retrieval.c.sha256,
                raw_retrieval.c.retrieved_at,
                raw_object.c.size_bytes,
            )
            .join(raw_object)
            .where(raw_retrieval.c.run_id == run_id)
            .order_by(raw_retrieval.c.url)
        )
        return self._all(query)

    def software(self, run_id: UUID) -> Record | None:
        """Return the software of the newest attempt, which is the one that produced the result."""
        query = (
            sa.select(software.c.hash, software.c.details)
            .join(run_attempt)
            .where(run_attempt.c.run_id == run_id)
            .where(
                run_attempt.c.number
                == sa.select(run.c.current_attempt).where(run.c.id == run_id).scalar_subquery()
            )
        )
        records = self._all(query)
        return {"hash": records[0]["hash"], **records[0]["details"]} if records else None

    def progress(self, panel_id: UUID) -> list[Record]:
        """Count the stations of a panel by dataset, period and status of their newest run."""
        dataset_id, location_id, start, end = (
            run.c.parameters[name].astext for name in ("dataset_id", "location_id", "start", "end")
        )
        newest = (
            sa.select(
                dataset_id.label("dataset_id"),
                start.label("start"),
                end.label("end"),
                run.c.status,
            )
            .ext(distinct_on(dataset_id, location_id, start, end))
            .where(run.c.kind == "ingestion", run.c.parameters["panel_id"].astext == str(panel_id))
            .order_by(dataset_id, location_id, start, end, run.c.created_at.desc())
            .subquery()
        )
        return self._all(
            sa.select(newest, sa.func.count().label("stations"))
            .group_by(*newest.c)
            .order_by(*newest.c)
        )

    def newest_panel(self) -> UUID | None:
        """Return the panel that was chosen last."""
        query = (
            sa.select(run.c.id)
            .where(run.c.kind == "panel", run.c.status == RunStatus.SUCCEEDED)
            .order_by(run.c.created_at.desc())
            .limit(1)
        )
        records = self._all(query)
        return records[0]["id"] if records else None

    def coverage(self) -> list[Record]:
        """List what was retrieved for each place, with its days and position."""
        parameters = run.c.parameters
        query = (
            sa.select(
                parameters["dataset_id"].astext.label("dataset_id"),
                parameters["location_id"].astext.label("location_id"),
                parameters["start"].astext.cast(sa.Date).label("start"),
                parameters["end"].astext.cast(sa.Date).label("end"),
                parameters["latitude"].astext.cast(sa.Float).label("latitude"),
                parameters["longitude"].astext.cast(sa.Float).label("longitude"),
            )
            .distinct()
            .join(dataset_version, dataset_version.c.id == run.c.output_version_id)
            .where(run.c.kind == "ingestion", dataset_version.c.state == VersionState.READY)
            .order_by("dataset_id", "location_id", "start", "end")
        )
        return self._all(query)

    def stored_places(self) -> list[Record]:
        """Return the version with the longest period for each dataset and place.

        The position is the newest one that the provider lists, or the one that was asked for.
        """
        parameters = run.c.parameters
        dataset_id, location_id = (
            parameters[name].astext for name in ("dataset_id", "location_id")
        )
        days = dataset_version.c.last_interval_end - dataset_version.c.first_interval_start
        listed = dataset_version.c.summary["sources"][-1]["location_history"][-1]
        query = (
            sa.select(
                dataset_id.label("dataset_id"),
                location_id.label("location_id"),
                dataset_version.c.id.label("version_id"),
                dataset_version.c.first_interval_start,
                dataset_version.c.last_interval_end,
                *(
                    sa.func.coalesce(listed[name].astext, parameters[name].astext)
                    .cast(sa.Float)
                    .label(name)
                    for name in ("latitude", "longitude")
                ),
            )
            .ext(distinct_on(dataset_id, location_id))
            .select_from(run)
            .join(dataset_version, dataset_version.c.id == run.c.output_version_id)
            .where(run.c.kind == "ingestion", dataset_version.c.state == VersionState.READY)
            .order_by(dataset_id, location_id, days.desc(), run.c.created_at.desc())
        )
        return self._all(query)

    def results(self, operation: str, limit: int, version_id: UUID | None = None) -> list[Record]:
        """List the newest finished analyses of one kind, optionally only those of one version.

        Repeated requests appear once.
        """
        finished = (RunStatus.SUCCEEDED, RunStatus.INSUFFICIENT_DATA)
        different = (
            sa.select(run.c.id, run.c.parameters, run.c.result, run.c.created_at)
            .ext(distinct_on(run.c.parameters))
            .where(
                run.c.kind == "analysis",
                run.c.parameters["operation"].astext == operation,
                run.c.status.in_(finished),
                run.c.parent_id.is_(None),
            )
            .order_by(run.c.parameters, run.c.created_at.desc())
        )
        if version_id is not None:
            different = different.where(run.c.parameters["version_id"].astext == str(version_id))
        newest = different.subquery()
        return self._all(sa.select(newest).order_by(newest.c.created_at.desc()).limit(limit))

    def finished_panels(self, limit: int) -> list[Record]:
        """List the newest panels, without their stations."""
        return self._all(
            sa.select(run.c.id, run.c.parameters, run.c.created_at)
            .where(run.c.kind == "panel", run.c.status == RunStatus.SUCCEEDED)
            .order_by(run.c.created_at.desc())
            .limit(limit)
        )

    def _all(self, query: sa.Select[Any]) -> list[Record]:
        with self._engine.connect() as connection:
            return [dict(row) for row in connection.execute(query).mappings()]

    def _one(self, query: sa.Select[Any], what: str) -> Record:
        if records := self._all(query):
            return records[0]
        raise NotFoundError(f"{what} does not exist")

    def _page(self, query: sa.Select[Any], table: sa.Table, limit: int, cursor: str | None) -> Page:
        """Continue after the last record seen, so new records cannot shift the pages."""
        position = sa.tuple_(table.c.created_at, table.c.id)
        if cursor is not None:
            created_at, record_id = _decode(cursor)
            query = query.where(position < sa.tuple_(created_at, record_id))
        query = query.order_by(table.c.created_at.desc(), table.c.id.desc()).limit(limit + 1)
        items = self._all(query)
        more = len(items) > limit
        items = items[:limit]
        return Page(items, _encode(items[-1]) if more else None)


_location_id = run.c.parameters["location_id"].astext
_VERSION_TABLES = dataset_version.join(dataset).join(run, run.c.id == dataset_version.c.run_id)

_VERSION: Sequence[sa.ColumnElement[Any]] = (
    dataset_version.c.id,
    dataset_version.c.dataset_id,
    dataset_version.c.run_id,
    dataset_version.c.state,
    dataset_version.c.schema_version,
    dataset_version.c.content_hash,
    dataset_version.c.row_count,
    dataset_version.c.first_interval_start,
    dataset_version.c.last_interval_end,
    dataset_version.c.failure_reason,
    dataset_version.c.created_at,
    _location_id.label("location_id"),
    dataset.c.origin,
    dataset.c.licence,
    dataset.c.attribution,
    ~sa.exists()
    .where(
        stored_file.c.version_id == dataset_version.c.id,
        stored_file.c.state != FileState.PRESENT,
    )
    .correlate(dataset_version)
    .label("files_intact"),
)

_RUN: Sequence[sa.ColumnElement[Any]] = (
    run.c.id,
    run.c.kind,
    run.c.parameters,
    run.c.status,
    run.c.current_attempt,
    run.c.code_version,
    run.c.parent_id,
    run.c.output_version_id,
    run.c.error,
    run.c.cancel_requested_at,
    run.c.created_at,
    run.c.finished_at,
)


def _encode(record: Record) -> str:
    return base64.urlsafe_b64encode(
        f"{record['created_at'].isoformat()}|{record['id']}".encode()
    ).decode()


def _decode(cursor: str) -> tuple[datetime, UUID]:
    try:
        created_at, record_id = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        moment = datetime.fromisoformat(created_at)
        if moment.tzinfo is None:
            raise ValueError("no time zone")
        return moment, UUID(record_id)
    except (ValueError, binascii.Error) as error:
        raise InvalidCursorError("the cursor is not valid") from error
