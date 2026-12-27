"""Measure how often the 95% interval of a change contains the true change.

The weather is artificial, so the true change is known. Each kind of weather takes about a minute:

    uv run python scripts/measure_intervals.py
"""

from concurrent.futures import ProcessPoolExecutor
from itertools import product

import numpy as np
import pandas as pd
from scipy import signal

from terrascope.analytics.change import estimate_change
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN

YEARS = 11
SERIES = 150
BATCHES = 4
RESAMPLES = 250
PER_DECADE = 1.0

WEATHER = {
    "no memory": (0.0, False),
    "memory 0.3, as in German temperatures": (0.3, False),
    "memory 0.6": (0.6, False),
    "skewed like rain, memory 0.1": (0.1, True),
}


def count_hits(task: tuple[str, int]) -> int:
    """Count the intervals of one batch that contain the true change."""
    memory, skewed = WEATHER[task[0]]
    random = np.random.default_rng(task[1])
    months = 12 * YEARS
    index = pd.period_range("2015-01", periods=months, freq="M")
    hits = 0
    for number in range(SERIES):
        noise = (
            random.gamma(3, size=months + 100) - 3 if skewed else random.normal(size=months + 100)
        )
        weather = signal.lfilter([1], [1, -memory], noise)[100:]
        series = pd.Series(PER_DECADE * np.arange(months) / 120 + weather, index=index)
        result = estimate_change(series, AIR_TEMPERATURE_MEAN, number, RESAMPLES)
        if result.change_low is None or result.change_high is None:
            raise RuntimeError(result.reason)
        hits += result.change_low <= PER_DECADE * YEARS / 10 <= result.change_high
    return hits


def main() -> None:
    """Print the share for each kind of weather."""
    tasks = list(product(WEATHER, range(BATCHES)))
    with ProcessPoolExecutor() as pool:
        hits = list(pool.map(count_hits, tasks))
    for name in WEATHER:
        found = sum(
            count for (weather, _), count in zip(tasks, hits, strict=True) if weather == name
        )
        print(f"{found / SERIES / BATCHES:.1%}  {name}")


if __name__ == "__main__":
    main()
