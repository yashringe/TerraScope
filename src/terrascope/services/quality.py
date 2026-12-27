"""Quality reports of stored versions."""

from datetime import date
from uuid import UUID

from terrascope.analytics.quality import QualityReport, check_quality
from terrascope.domain.periods import DatePeriod
from terrascope.storage.catalogue import Catalogue
from terrascope.storage.versions import VersionStore


class QualityService:
    """Calculates reports when someone asks for them.

    A version never changes, so a stored report could only become outdated by better rules.
    """

    def __init__(self, catalogue: Catalogue, versions: VersionStore) -> None:
        self._catalogue = catalogue
        self._versions = versions

    def report(self, version_id: UUID) -> QualityReport:
        """Examine a version over the period that was requested from the provider.

        Raises:
            NotFoundError: If the version does not exist.
            VersionUnavailableError: If it is not ready or damaged.
        """
        observations = self._versions.read(version_id)
        run = self._catalogue.run(self._catalogue.version(version_id)["run_id"])
        start, end = (date.fromisoformat(run["parameters"][name]) for name in ("start", "end"))
        return check_quality(observations, DatePeriod(start, end))
