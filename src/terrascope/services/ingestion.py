"""Ingestion: from a request to a stored dataset version."""

from dataclasses import asdict
from datetime import date
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from terrascope.domain.periods import DatePeriod
from terrascope.providers.base import Chunk, ParsedData, Provider, RawObject, RetrievalRequest
from terrascope.services.execution import Checkpoint
from terrascope.storage import queue, runs
from terrascope.storage.files import FileStore
from terrascope.storage.raw import RawStore
from terrascope.storage.schema import dataset
from terrascope.storage.versions import Publication, VersionStore

KIND = "ingestion"


class IngestionService:
    """Retrieves observations from one provider and stores them as an immutable version."""

    def __init__(self, engine: sa.Engine, files: FileStore, provider: Provider) -> None:
        self._engine = engine
        self._provider = provider
        self._raw = RawStore(engine, files)
        self._versions = VersionStore(engine, files)

    def submit(self, request: RetrievalRequest, idempotency_key: str | None = None) -> UUID:
        """Queue a run for the request. A worker downloads the data later.

        Raises:
            PermanentProviderError: If the provider can never answer this request.
            RunConflictError: If the idempotency key belongs to a different request.
            QueueFullError: If too many runs are unfinished.
        """
        self._provider.check(request)
        parameters = {
            "dataset_id": self._provider.describe().dataset_id,
            "location_id": request.location_id,
            "start": request.period.start.isoformat(),
            "end": request.period.end.isoformat(),
        }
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
        request = RetrievalRequest(
            parameters["location_id"],
            DatePeriod(
                date.fromisoformat(parameters["start"]), date.fromisoformat(parameters["end"])
            ),
        )
        dataset_id = self._register_dataset()
        raw = []
        for chunk in self._provider.plan(request):
            checkpoint()
            raw.append(self._retrieve(attempt.run_id, chunk))
        checkpoint()
        parsed = [self._provider.parse(item, request.period) for item in raw]
        merged = self._provider.combine([part.observations for part in parsed])
        summary = {
            "sources": [_describe(*pair) for pair in zip(raw, parsed, strict=True)],
            "replaced_rows": merged.replaced_rows,
            "changed_values": merged.changed_values,
        }
        return self._versions.publish(attempt, dataset_id, merged.observations, summary)

    def _retrieve(self, run_id: UUID, chunk: Chunk) -> RawObject:
        if stored := self._raw.load(run_id, chunk.url):
            content, retrieved_at = stored
            return RawObject(chunk, content, retrieved_at)
        raw = self._provider.fetch(chunk)
        self._raw.save(run_id, chunk.url, chunk.role, raw.content, raw.sha256, raw.retrieved_at)
        return raw

    def _register_dataset(self) -> str:
        description = self._provider.describe()
        values = {
            "title": description.title,
            "provider": description.provider,
            "origin": description.origin,
            "licence": description.licence,
            "attribution": description.attribution,
            "documentation_url": description.documentation_url,
        }
        with self._engine.begin() as connection:
            connection.execute(
                insert(dataset)
                .values(id=description.dataset_id, **values)
                .on_conflict_do_update(index_elements=["id"], set_=values)
            )
        return description.dataset_id


def _describe(raw: RawObject, parsed: ParsedData) -> dict[str, Any]:
    """Facts that later steps need to interpret the values, in a form JSON can hold."""
    return {
        "role": raw.chunk.role,
        "sha256": raw.sha256,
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
