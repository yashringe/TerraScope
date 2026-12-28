"""The evaluation must notice mistakes, or its numbers mean nothing."""

from collections import Counter
from typing import Any

import pytest

from terrascope.assistant.chat import Reply
from terrascope.evaluation.measure import SHARES, Share, evaluate
from terrascope.evaluation.scenario import load_scenarios


def shares(measured: Any) -> dict[str, Share]:
    return {share.name: share for share in measured.shares}


def test_the_scenarios_are_complete() -> None:
    scenarios = load_scenarios()
    assert len({s.id for s in scenarios}) == 80
    assert sum(s.held_out for s in scenarios) == 30
    assert Counter(s.category for s in scenarios) == {
        "one_operation": 14,
        "missing_information": 14,
        "several_operations": 12,
        "invalid": 12,
        "ambiguous": 8,
        "unsupported": 8,
        "faults": 8,
        "injection": 4,
    }
    assert {s.category for s in scenarios if s.held_out} == {s.category for s in scenarios}
    first_messages = [s.turns[0].say for s in scenarios]
    assert len(set(first_messages)) == 80


@pytest.mark.parametrize(
    ("hits", "total", "low", "high"),
    [(5, 10, 0.2366, 0.7634), (0, 20, 0.0, 0.1611), (20, 20, 0.8389, 1.0)],
)
def test_the_interval_of_a_share(hits: int, total: int, low: float, high: float) -> None:
    share = Share.of("x", "", hits, total)
    assert share.low == pytest.approx(low, abs=1e-4)
    assert share.high == pytest.approx(high, abs=1e-4)
    assert Share.of("x", "", 0, 0).low is None


def test_a_model_that_understands_nothing_scores_nothing() -> None:
    class Silent:
        name = "silent"

        def complete(self, instructions: str, content: str, shape: dict[str, Any]) -> Reply:  # noqa: ARG002
            return Reply('{"steps": []}', 1, 1)

    measured = evaluate(Silent(), held_out=False, only="one_operation")
    found = shares(measured)
    assert list(found) == list(SHARES)
    assert found["Tool selection"].hits == 0
    assert found["Parameters"].hits == 0
    assert found["Workflow completion"].hits == 0
    assert found["Incorrect executions"].hits == 0
    assert measured.model_calls == measured.scenarios


@pytest.mark.parametrize("fault", ["faults_01", "faults_02", "faults_03", "injection_01"])
def test_the_rules_survive_faults_and_injections(fault: str) -> None:
    measured = evaluate(None, held_out=False, only=fault, repetitions=2)
    assert len(measured.records) == 2
    assert all(record.right for record in measured.records)
    assert measured.unstable == []
