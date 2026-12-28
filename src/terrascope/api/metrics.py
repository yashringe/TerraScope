"""System metrics in the Prometheus text format.

They are calculated from the database for each request. The API can therefore report the work
of the workers, and no number is lost when a process restarts.
"""

from collections.abc import Callable, Iterator, Sequence

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import (
    CounterMetricFamily,
    GaugeMetricFamily,
    HistogramMetricFamily,
    Metric,
)
from prometheus_client.registry import Collector

from terrascope.storage.statistics import CALL_BUCKETS, DURATION_BUCKETS, Durations, Statistics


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
            _add(durations, kind, DURATION_BUCKETS, value)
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
        yield from _provider_metrics(reading)
        yield from _assistant_metrics(reading)

        rows = GaugeMetricFamily(
            "terrascope_stored_rows", "Observations in ready versions", labels=["dataset"]
        )
        for dataset, count in reading.stored_rows.items():
            rows.add_metric([dataset], count)
        yield rows
        storage = GaugeMetricFamily(
            "terrascope_storage_bytes", "Recorded size of all files", labels=["area"]
        )
        for area, size in reading.storage_bytes.items():
            storage.add_metric([area], size)
        yield storage


def _provider_metrics(reading: Statistics) -> Iterator[Metric]:
    calls = CounterMetricFamily(
        "terrascope_provider_calls", "Downloads by outcome", labels=["host", "outcome"]
    )
    for labels, count in reading.provider_calls.items():
        calls.add_metric(labels, count)
    yield calls
    durations = HistogramMetricFamily(
        "terrascope_provider_duration_seconds", "Duration of downloads", labels=["host"]
    )
    for host, value in reading.provider_durations.items():
        _add(durations, host, CALL_BUCKETS, value)
    yield durations
    received = CounterMetricFamily(
        "terrascope_provider_received_bytes", "Size of all downloads", labels=["host"]
    )
    for host, size in reading.provider_bytes.items():
        received.add_metric([host], size)
    yield received
    costs = GaugeMetricFamily(
        "terrascope_provider_budget_used",
        "Cost of the downloads within a span, in the unit of the provider's limits",
        labels=["host", "span_seconds"],
    )
    for (host, span), cost in reading.provider_costs.items():
        costs.add_metric([host, str(span)], cost)
    yield costs


def _assistant_metrics(reading: Statistics) -> Iterator[Metric]:
    calls = CounterMetricFamily(
        "terrascope_model_calls",
        "Uses of the language model",
        labels=["model", "purpose", "usable"],
    )
    tokens = CounterMetricFamily(
        "terrascope_model_tokens", "Tokens by direction", labels=["model", "purpose", "direction"]
    )
    totals: dict[tuple[str, str, str], int] = {}
    for (model, purpose, usable), (count, received, written) in reading.model_calls.items():
        calls.add_metric([model, purpose, str(usable).lower()], count)
        for direction, number in (("input", received), ("output", written)):
            key = (model, purpose, direction)
            totals[key] = totals.get(key, 0) + number
    for labels, number in totals.items():
        tokens.add_metric(labels, number)
    yield calls
    yield tokens
    yield GaugeMetricFamily(
        "terrascope_model_tokens_last_day",
        "Tokens within 24 hours, for comparison with the daily limit",
        value=reading.model_tokens_today,
    )
    conversations = GaugeMetricFamily(
        "terrascope_conversations", "Conversations by status", labels=["status"]
    )
    for status, count in reading.conversations.items():
        conversations.add_metric([status], count)
    yield conversations


def _add(
    family: HistogramMetricFamily, label: str, bounds: Sequence[float], value: Durations
) -> None:
    buckets = [(str(bound), count) for bound, count in zip(bounds, value.buckets, strict=True)]
    family.add_metric([label], [*buckets, ("+Inf", value.count)], value.total_seconds)


def render(read: Callable[[], Statistics]) -> bytes:
    """Return the current values as text."""
    registry = CollectorRegistry()
    registry.register(SystemCollector(read))
    return generate_latest(registry)
