"""Ingestion: from a request to a stored dataset version."""

from collections.abc import Iterator, Mapping
from dataclasses import asdict
from datetime import date
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from terrascope.domain.errors import NotFoundError
from terrascope.domain.geography import Point
from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import ParsedData, Provider, RawObject, RetrievalRequest
from terrascope.services.downloads import Downloader
from terrascope.services.execution import Checkpoint
from terrascope.storage import queue, runs
from terrascope.storage.files import FileStore
from terrascope.storage.schema import dataset
from terrascope.storage.versions import Publication, VersionStore

KIND = "ingestion"


class IngestionService:
    """Retrieves observations and stores them as an immutable version.

    Args:
        engine: Database for runs and versions.
        files: Directory tree for the versions.
        providers: The source of each dataset, by the ID of the dataset.
        downloader: Gets the files of a provider.
    """

    def __init__(
        self,
        engine: sa.Engine,
        files: FileStore,
        providers: Mapping[str, Provider],
        downloader: Downloader,
    ) -> None:
        self._engine = engine
        self._providers = providers
        self._downloader = downloader
        self._versions = VersionStore(engine, files)

    def submit(
        self, dataset_id: str, request: RetrievalRequest, idempotency_key: str | None = None
    ) -> UUID:
        """Queue a run for the request. A worker downloads the data later.

        Raises:
            NotFoundError: If there is no such dataset.
            PermanentProviderError: If the provider can never answer this request.
            RunConflictError: If the idempotency key belongs to a different request.
            QueueFullError: If too many runs are unfinished.
        """
        self.provider(dataset_id).check(request)
        parameters = to_parameters(dataset_id, request)
        with self._engine.begin() as connection:
            run_id, created = runs.create_run(connection, KIND, parameters, idempotency_key)
            if created:
                runs.require_capacity(connection)
                queue.dispatch(connection, run_id)
        return run_id

    def perform(
        self, attempt: runs.Attempt, parameters: dict[str, Any], checkpoint: Checkpoint
    ) -> Publication:
        """Perform one attempt of a run. Files that were already downloaded are used again."""
        request = _to_request(parameters)
        provider = self.provider(parameters["dataset_id"])
        dataset_id = self._register_dataset(provider)
        files: list[dict[str, str]] = []

        def download() -> Iterator[RawObject]:
            for chunk in provider.plan(request):
                raw = self._downloader.get(attempt.run_id, provider, chunk, checkpoint)
                files.append({"role": chunk.role, "sha256": raw.sha256})
                yield raw

        reading = provider.read(download(), request.period)
        checkpoint()
        merged = reading.merged
        summary = {
            "sources": [
                file | _describe(part) for file, part in zip(files, reading.parts, strict=True)
            ],
            "replaced_rows": merged.replaced_rows,
            "changed_values": merged.changed_values,
        }
        if reading.details:
            summary["details"] = reading.details
        return self._versions.publish(attempt, dataset_id, merged.observations, summary)

    def provider(self, dataset_id: str) -> Provider:
        """Return the source of a dataset, or raise NotFoundError."""
        if dataset_id not in self._providers:
            known = ", ".join(sorted(self._providers))
            raise NotFoundError(f"dataset {dataset_id!r} does not exist, expected one of {known}")
        return self._providers[dataset_id]

    def _register_dataset(self, provider: Provider) -> str:
        description = provider.describe()
        values = {
            "title": description.title,
            "provider": description.provider,
            "origin": description.origin,
            "licence": description.licence,
            "attribution": description.attribution,
            "documentation_url": description.documentation_url,
            "variables": list(description.variables),
        }
        with self._engine.begin() as connection:
            connection.execute(
                insert(dataset)
                .values(id=description.dataset_id, **values)
                .on_conflict_do_update(index_elements=["id"], set_=values)
            )
        return description.dataset_id


def to_parameters(dataset_id: str, request: RetrievalRequest) -> dict[str, Any]:
    """Write a request in the form that a run stores."""
    parameters: dict[str, Any] = {
        "dataset_id": dataset_id,
        "location_id": request.location_id,
        "start": request.period.start.isoformat(),
        "end": request.period.end.isoformat(),
    }
    if request.point is not None:
        parameters["latitude"] = request.point.latitude
        parameters["longitude"] = request.point.longitude
    return parameters


def _to_request(parameters: Mapping[str, Any]) -> RetrievalRequest:
    start, end = (date.fromisoformat(parameters[name]) for name in ("start", "end"))
    point = None
    if "latitude" in parameters:
        point = Point(parameters["latitude"], parameters["longitude"])
    return RetrievalRequest(parameters["location_id"], DatePeriod(start, end), point)


def _describe(parsed: ParsedData) -> dict[str, Any]:
    """Facts that later steps need to interpret the values, in a form JSON can hold."""
    return {
        "rows": parsed.observations.num_rows,
        "unmeasured_rows": parsed.unmeasured_rows,
        "regimes": [_as_json(regime) for regime in parsed.regimes],
        "location_history": [_as_json(period) for period in parsed.location_history],
    }


def _as_json(record: Any) -> dict[str, Any]:
    return {
        key: value.isoformat() if isinstance(value, date) else value
        for key, value in asdict(record).items()
    }
