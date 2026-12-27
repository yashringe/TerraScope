"""Where a result comes from: its inputs, the software and the original downloads."""

from enum import StrEnum
from typing import Any
from uuid import UUID

from terrascope.domain.lifecycle import RunStatus
from terrascope.storage.catalogue import Catalogue, Record
from terrascope.storage.files import FileStore
from terrascope.storage.versions import has_size


class Reproducibility(StrEnum):
    """What can be promised about repeating a run."""

    STORED = "stored"
    """Everything the run read is still stored, so it can be repeated exactly."""

    DOWNLOAD_AGAIN = "download_again"
    """Something is lost. A new download can be compared with the recorded checksums, but only
    the provider decides whether it is still the same."""


class ProvenanceService:
    """Follows a result back to the files that the provider delivered."""

    def __init__(self, catalogue: Catalogue, files: FileStore) -> None:
        self._catalogue = catalogue
        self._files = files

    def of_version(self, version_id: UUID) -> Record:
        """Return the provenance of the run that created a version."""
        run_id: UUID = self._catalogue.version(version_id)["run_id"]
        return self.of_run(run_id)

    def of_run(self, run_id: UUID) -> Record:
        """Return the run, its software and its inputs, each with its own provenance."""
        run = self._catalogue.run(run_id)
        inputs = [
            {
                "role": role,
                "version": self._catalogue.version(version_id),
                "provenance": self.of_version(version_id),
            }
            for role, version_id in self._catalogue.inputs(run_id)
        ]
        downloads = [self._with_state(record) for record in self._catalogue.downloads(run_id)]
        return {
            "run": run,
            "software": self._catalogue.software(run_id),
            "inputs": inputs,
            "downloads": downloads,
            "reproducibility": _judge(run, inputs, downloads),
        }

    def _with_state(self, download: Record) -> Record:
        path = self._files.raw_path(download["sha256"])
        return {**download, "stored": has_size(path, download["size_bytes"])}


def _judge(
    run: Record, inputs: list[dict[str, Any]], downloads: list[Record]
) -> Reproducibility | None:
    if run["status"] not in (RunStatus.SUCCEEDED, RunStatus.INSUFFICIENT_DATA):
        return None
    intact = [item["version"]["files_intact"] for item in inputs]
    stored = [download["stored"] for download in downloads]
    if all(intact) and all(stored):
        return Reproducibility.STORED
    return Reproducibility.DOWNLOAD_AGAIN
