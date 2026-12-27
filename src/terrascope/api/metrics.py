"""System metrics in the Prometheus text format.

They are calculated from the database for each request. The API can therefore report the work
of the workers, and no number is lost when a process restarts.
"""

from collections.abc import Callable, Iterator

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import (
    CounterMetricFamily,
    GaugeMetricFamily,
    HistogramMetricFamily,
    Metric,
)
from prometheus_client.registry import Collector

from terrascope.storage.statistics import DURATION_BUCKETS, Statistics


class SystemCollector(Collector):
    """Takes one reading per request."""

    def __init__(self, read: Callable[[], Statistics]) -> None:
        self._read = read

    def collect(self) -> Iterator[Metric]:
        """Yield every metric."""
        reading = self._read()

        runs = GaugeMetricFamily(
            "terrascope_unfinished_runs", "Runs that have not ended", labels=["kind", "status"]
        )
        for labels, count in reading.unfinished_runs.items():
            runs.add_metric(labels, count)
        yield runs
        yield GaugeMetricFamily(
            "terrascope_oldest_wait_seconds",
            "How long the oldest run that could start now has been waiting",
            value=reading.oldest_wait_seconds,
        )
        failed = CounterMetricFamily(
            "terrascope_failed_runs", "Runs that failed", labels=["kind", "reason"]
        )
        for labels, count in reading.failed_runs.items():
            failed.add_metric(labels, count)
        yield failed
        durations = HistogramMetricFamily(
            "terrascope_attempt_duration_seconds", "Duration of finished attempts", labels=["kind"]
        )
        for kind, value in reading.durations.items():
            buckets = [
                (str(bound), count)
                for bound, count in zip(DURATION_BUCKETS, value.buckets, strict=True)
            ]
            durations.add_metric([kind], [*buckets, ("+Inf", value.count)], value.total_seconds)
        yield durations
        files = GaugeMetricFamily(
            "terrascope_damaged_files", "Files that are missing or orphaned", labels=["state"]
        )
        for state, count in reading.damaged_files.items():
            files.add_metric([state], count)
        yield files
        yield GaugeMetricFamily(
            "terrascope_workers", "Workers seen in the last 30 seconds", value=reading.workers
        )


def render(read: Callable[[], Statistics]) -> bytes:
    """Return the current values as text."""
    registry = CollectorRegistry()
    registry.register(SystemCollector(read))
    return generate_latest(registry)
