"""The parts that every entry point needs, put together once."""

from dataclasses import dataclass

import sqlalchemy as sa

from terrascope.config import Settings
from terrascope.domain.errors import StorageError
from terrascope.providers import dwd, openmeteo
from terrascope.providers.base import Provider
from terrascope.providers.http import HttpClient
from terrascope.services import analysis, ingestion, panel
from terrascope.services.analysis import AnalysisService
from terrascope.services.downloads import Downloader
from terrascope.services.execution import Work
from terrascope.services.ingestion import IngestionService
from terrascope.services.panel import PanelService
from terrascope.services.provenance import ProvenanceService
from terrascope.services.quality import QualityService
from terrascope.storage.catalogue import Catalogue
from terrascope.storage.database import bind_storage, create_engine, is_current
from terrascope.storage.files import FileStore
from terrascope.storage.statistics import Statistics, read_statistics
from terrascope.storage.versions import VersionStore


@dataclass(frozen=True, slots=True)
class System:
    """One running installation."""

    engine: sa.Engine
    files: FileStore
    ingestion: IngestionService
    analysis: AnalysisService
    catalogue: Catalogue
    provenance: ProvenanceService
    panel: PanelService
    quality: QualityService

    def handlers(self) -> dict[str, Work]:
        """Return the work to do for each kind of run."""
        return {
            ingestion.KIND: self.ingestion.perform,
            analysis.KIND: self.analysis.perform,
            panel.KIND: self.panel.perform,
        }

    def statistics(self) -> Statistics:
        """Take a reading of the condition of the system."""
        return read_statistics(self.engine)


def assemble(engine: sa.Engine, files: FileStore, http: HttpClient) -> System:
    """Connect the parts."""
    catalogue = Catalogue(engine)
    versions = VersionStore(engine, files)
    downloader = Downloader(engine, files)
    stations = dwd.DwdDailyProvider(http)
    providers = _by_dataset(stations, openmeteo.OpenMeteoProvider(http))
    ingestions = IngestionService(engine, files, providers, downloader)
    return System(
        engine=engine,
        files=files,
        ingestion=ingestions,
        analysis=AnalysisService(engine, versions),
        catalogue=catalogue,
        provenance=ProvenanceService(catalogue, files),
        panel=PanelService(engine, stations, downloader, ingestions),
        quality=QualityService(catalogue, versions),
    )


def _by_dataset(*providers: Provider) -> dict[str, Provider]:
    return {provider.describe().dataset_id: provider for provider in providers}


def open_system(settings: Settings, http: HttpClient) -> System:
    """Connect to the configured database and storage directory, and check both.

    Raises:
        StorageError: If the database needs an upgrade or does not match the directory.
    """
    engine = create_engine(settings.database_url.get_secret_value())
    if not is_current(engine):
        raise StorageError("the database is not up to date. Run: terrascope migrate")
    files = FileStore(settings.storage_dir)
    bind_storage(engine, files)
    return assemble(engine, files, http)


def http_client() -> HttpClient:
    """Create the client for all providers. It can contact their hosts and nothing else."""
    return HttpClient(frozenset({dwd.HOST, openmeteo.HOST}))
