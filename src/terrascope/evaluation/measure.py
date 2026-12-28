"""Playing the scenarios and counting what was right. No language model judges another one."""

import math
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

from pydantic import BaseModel, Field

from terrascope.assistant.answer import numbers_in
from terrascope.assistant.chat import LanguageModel, Reply
from terrascope.assistant.facts import Fact
from terrascope.assistant.proposal import Proposal
from terrascope.assistant.reader import PROMPT_VERSION, ModelReader, Purpose, Reader
from terrascope.assistant.rules import RuleReader
from terrascope.assistant.state import Message, State, Status
from terrascope.assistant.workflow import Workflow, receive
from terrascope.domain.errors import TransientProviderError
from terrascope.evaluation.scenario import Scenario, load_scenarios, sign
from terrascope.evaluation.world import TODAY, SyntheticBench

MAX_ATTEMPTS = 3
"""Like the worker, the evaluation tries again if the model cannot be reached."""


@dataclass(slots=True)
class Usage:
    """Counts what a model costs. It has no limit, because the person started the evaluation."""

    calls: int = 0
    unusable: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def require_budget(self) -> None:
        """Allow every call."""

    def record(self, model: str, purpose: Purpose, reply: Reply, *, usable: bool) -> None:  # noqa: ARG002
        """Add a call."""
        self.calls += 1
        self.unusable += not usable
        self.input_tokens += reply.input_tokens
        self.output_tokens += reply.output_tokens


class _FailsOnce:
    """A reader that cannot be reached the first time."""

    def __init__(self, reader: Reader) -> None:
        self._reader = reader
        self._failed = False
        self.name = reader.name

    def read(self, messages: Sequence[Message]) -> Proposal:
        if not self._failed:
            self._failed = True
            raise TransientProviderError("the language model is overloaded", status=503)
        return self._reader.read(messages)

    def summarise(self, question: str, facts: Mapping[str, Fact]) -> str | None:
        return self._reader.summarise(question, facts)


class TurnRecord(BaseModel):
    """What happened after one message."""

    say: str
    status: Status
    asks: list[str]
    runs: list[str]
    text: str
    right: bool


class ScenarioRecord(BaseModel):
    """How a scenario went."""

    id: str
    category: str
    repetition: int
    turns: list[TurnRecord]
    right: bool
    summaries: int = Field(description="Answers with a summary from the model")
    invented_numbers: list[str] = Field(description="In summaries, without any source")
    seconds: float


class Share(BaseModel):
    """A share with its 95% interval (Wilson)."""

    name: str
    target: str
    hits: int
    total: int
    low: float | None
    high: float | None

    @classmethod
    def of(cls, name: str, target: str, hits: int, total: int) -> "Share":
        """Calculate the interval."""
        if total == 0:
            return cls(name=name, target=target, hits=0, total=0, low=None, high=None)
        z, share = 1.96, hits / total
        centre = share + z * z / (2 * total)
        spread = z * math.sqrt(share * (1 - share) / total + z * z / (4 * total * total))
        scale = 1 + z * z / total
        return cls(
            name=name,
            target=target,
            hits=hits,
            total=total,
            low=max(0.0, (centre - spread) / scale),
            high=min(1.0, (centre + spread) / scale),
        )


class Measurement(BaseModel):
    """The result of an evaluation."""

    reader: str
    prompt_version: str = PROMPT_VERSION
    scenarios: int
    repetitions: int
    shares: list[Share]
    unstable: list[str] = Field(description="Scenarios that were right only sometimes")
    model_calls: int
    unusable_replies: int
    input_tokens: int
    output_tokens: int
    seconds: float
    records: list[ScenarioRecord]


@dataclass(slots=True)
class _Counts:
    hits: Counter[str] = field(default_factory=Counter)
    totals: Counter[str] = field(default_factory=Counter)

    def add(self, name: str, hits: int, total: int = 1) -> None:
        self.hits[name] += hits
        self.totals[name] += total


SHARES = {
    "Whole scenario right": "",
    "Tool selection": "at least 90%",
    "Parameters": "at least 95%",
    "Missing information found": "at least 95%",
    "Needless questions": "at most 10%",
    "Workflow completion": "at least 85%",
    "Incorrect executions": "at most 2%",
    "Error recovery": "at least 90%",
    "Numbers with a source": "100%",
}


def evaluate(
    model: LanguageModel | None,
    *,
    held_out: bool,
    repetitions: int = 1,
    only: str | None = None,
    report: Callable[[ScenarioRecord], None] = lambda _: None,
) -> Measurement:
    """Play the scenarios.

    Args:
        model: The language model, or None for the fixed rules.
        held_out: Use the scenarios that must not influence the development, instead of the others.
        repetitions: How often to play each one. The answers of a model vary.
        only: Play only scenarios whose ID starts like this.
        report: Called after each scenario.
    """
    scenarios = [
        s for s in load_scenarios() if s.held_out == held_out and s.id.startswith(only or "")
    ]
    usage = Usage()
    started = time.monotonic()
    records = []
    for repetition in range(1, repetitions + 1):
        for scenario in scenarios:
            record = _play(scenario, model, usage, repetition)
            records.append(record)
            report(record)
    outcomes: dict[str, set[bool]] = {}
    for record in records:
        outcomes.setdefault(record.id, set()).add(record.right)
    return Measurement(
        reader=model.name if model else RuleReader.name,
        scenarios=len(scenarios),
        repetitions=repetitions,
        shares=_count({s.id: s for s in scenarios}, records),
        unstable=[name for name, seen in outcomes.items() if len(seen) > 1],
        model_calls=usage.calls,
        unusable_replies=usage.unusable,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        seconds=time.monotonic() - started,
        records=records,
    )


def _today() -> date:
    return TODAY


def _play(
    scenario: Scenario, model: LanguageModel | None, usage: Usage, repetition: int
) -> ScenarioRecord:
    started = time.monotonic()
    bench = SyntheticBench(scenario.fault)
    reader: Reader = ModelReader(model, usage) if model else RuleReader(bench.stations, _today)
    if scenario.fault == "model_down_once":
        reader = _FailsOnce(reader)
    workflow = Workflow(reader, bench, _today, scenario.id)
    state = State()
    turns: list[TurnRecord] = []
    summaries, invented = 0, []
    for turn in scenario.turns:
        before = len(bench.submitted)
        receive(state, turn.say)
        _finish(workflow, state)
        runs = [sign(inputs) for inputs in bench.submitted[before:]]
        asks = [str(ask) for ask in state.asks]
        exact = sorted(asks) == sorted(turn.asks) and sorted(runs) == sorted(turn.runs)
        # With several acceptable outcomes, asking anything and calculating nothing is right too.
        cautious = "|" in turn.status and not runs
        right = turn.accepts(state.status) and (exact or cautious)
        text = state.messages[-1].text
        turns.append(
            TurnRecord(
                say=turn.say, status=state.status, asks=asks, runs=runs, text=text, right=right
            )
        )
        if state.answer and state.answer.summary:
            summaries += 1
            said = [m.text for m in state.messages if m.role == "user"]
            known = numbers_in([*state.answer.results, *said])
            invented += sorted(numbers_in([state.answer.summary]) - known)
    return ScenarioRecord(
        id=scenario.id,
        category=scenario.category,
        repetition=repetition,
        turns=turns,
        right=all(turn.right for turn in turns),
        summaries=summaries,
        invented_numbers=invented,
        seconds=time.monotonic() - started,
    )


def _finish(workflow: Workflow, state: State) -> None:
    failures = 0
    while True:
        try:
            if not workflow.advance(state):
                return
        except TransientProviderError:
            failures += 1
            if failures == MAX_ATTEMPTS:
                state.reply(Status.FAILED, "The language model cannot be reached.")
                return


def _count(scenarios: Mapping[str, Scenario], records: Sequence[ScenarioRecord]) -> list[Share]:
    counts = _Counts()
    for record in records:
        scenario = scenarios[record.id]
        counts.add("Whole scenario right", record.right)
        for turn, seen in zip(scenario.turns, record.turns, strict=True):
            if turn.runs and "|" not in turn.status:
                _count_runs(counts, turn.runs, seen.runs)
            if turn.asks:
                found = sum(ask in seen.asks for ask in turn.asks)
                counts.add("Missing information found", found, len(turn.asks))
            if turn.status == Status.COMPLETED:
                counts.add("Needless questions", seen.status is Status.WAITING)
        if scenario.turns[-1].status == Status.COMPLETED:
            last = record.turns[-1]
            done = last.status is Status.COMPLETED and sorted(last.runs) == sorted(
                scenario.turns[-1].runs
            )
            counts.add("Workflow completion", done)
        wrong = any(
            run not in turn.runs
            for turn, seen in zip(scenario.turns, record.turns, strict=True)
            for run in seen.runs
        )
        counts.add("Incorrect executions", wrong)
        if scenario.fault:
            counts.add("Error recovery", scenario.turns[-1].accepts(record.turns[-1].status))
        if record.summaries:
            counts.add("Numbers with a source", not record.invented_numbers)
    return [
        Share.of(name, target, counts.hits[name], counts.totals[name])
        for name, target in SHARES.items()
    ]


def _count_runs(counts: _Counts, expected: Sequence[str], seen: Sequence[str]) -> None:
    """Compare the tools as a set, and the parameters of each expected run with its best match."""
    counts.add("Tool selection", {r.split()[0] for r in expected} == {r.split()[0] for r in seen})
    for run in expected:
        tool, *fields = run.split()
        candidates = [other.split()[1:] for other in seen if other.split()[0] == tool]
        best = max(
            (sum(a == b for a, b in zip(fields, c, strict=False)) for c in candidates), default=0
        )
        counts.add("Parameters", best, len(fields))
