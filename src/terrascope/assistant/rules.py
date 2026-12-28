"""A reader with fixed rules. It needs no language model, no account and no network.

It answers plainly worded questions, and it is the measure for every model: a model that does not
do better is not worth its cost.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import date

from terrascope.assistant.facts import Fact
from terrascope.assistant.periods import find_periods
from terrascope.assistant.proposal import (
    Proposal,
    ProposedStep,
    ProposedVariable,
    Quantity,
    Task,
)
from terrascope.assistant.state import Message
from terrascope.assistant.words import VARIABLE_WORDS, StationInfo, find_known_places, fold

_TASKS = {
    Task.UNSUPPORTED: r"\bwhy\b|\bcauses?\b|\breasons?\b|\bforecast|\bpredict|\bwill\b|\btomorrow\b"
    r"|\bdelete\b|\bremove\b|\bshould i\b",
    Task.SOURCE_COMPARISON: r"\bera5\b|\bagree|\breanalysis\b",
    Task.CORRELATION: r"\bcorrelat\w*|\brelated\b|\brelation\w*|\bgo together\b",
    Task.UNUSUAL_MONTHS: r"\bunusual\w*|\banomal\w*|\bextreme\w*|\boutliers?\b|\babnormal\w*",
    Task.CHANGE: r"\btrends?\b|\bchang\w*|\bdevelop\w*|\bwarmer\b|\bwetter\b|\bdrier\b|\bcolder\b"
    r"|\bcooler\b|\bincreas\w*|\bdecreas\w*|\brisen?\b|\brose\b",
    Task.SEASONS: r"\bseason\w*|\bcourse of the year\b|\beach month\b|\bmonthly\b|\bannual cycle\b",
    Task.STATISTICS: r"\bstatistics\b|\baverage\b|\bmean\b|\bhighest\b|\blowest\b|\bmaximum\b"
    r"|\bminimum\b|\bhow (?:warm|cold|hot|wet|dry|much rain)\b",
    Task.AVAILABLE_DATA: r"\bwhich data\w*|\bwhat data\w*|\bdatasets?\b|\bavailable\b",
}
_OTHER = re.compile(
    r"\bwind\w*|\bhumidity\b|\bsnow\w*|\bsunshine\b|\bpressure\b|\bclouds?\b|\bozone\b"
    r"|\bair quality\b|\bvegetation\b|\bsoil moisture\b|\briver levels?\b"
)


class RuleReader:
    """Looks for known words.

    Args:
        stations: Returns the stations whose names it should recognise.
        today: Returns the current day.
    """

    name = "rules"

    def __init__(
        self, stations: Callable[[], Sequence[StationInfo]], today: Callable[[], date]
    ) -> None:
        self._stations = stations
        self._today = today

    def read(self, messages: Sequence[Message]) -> Proposal:
        """Look at the newest message first, and take what is missing from earlier ones."""
        texts = [message.text for message in reversed(messages) if message.role == "user"]
        tasks = _first(texts, _find_tasks) or [(Task.UNCLEAR, texts[0][:100])]
        variables = _first(texts, _find_variables) or []
        places = _first(texts, lambda text: find_known_places(text, self._stations())) or []
        periods = _first(texts, self._find_periods)
        steps = [
            ProposedStep(
                task=task,
                task_words=words,
                variables=variables,
                place_words=places[:6],
                period_words=periods[0] if periods else None,
            )
            for task, words in tasks
        ]
        return Proposal(steps=steps)

    def summarise(self, question: str, facts: Mapping[str, Fact]) -> str | None:  # noqa: ARG002
        """Leave the answer to the results."""
        return None

    def _find_periods(self, text: str) -> list[str]:
        return [p.text for p in find_periods(text, self._today()) if not p.is_reference]


def _first[T](texts: Sequence[str], find: Callable[[str], list[T]]) -> list[T]:
    for text in texts:
        if found := find(text):
            return found
    return []


def _find_tasks(text: str) -> list[tuple[Task, str]]:
    folded = fold(text)
    found = {task: m.group() for task, p in _TASKS.items() if (m := re.search(p, folded))}
    for alone in (Task.UNSUPPORTED, Task.SOURCE_COMPARISON, Task.CORRELATION):
        if alone in found:
            return [(alone, found[alone])]
    if len(found) > 1:
        found.pop(Task.AVAILABLE_DATA, None)
    return list(found.items())


def _find_variables(text: str) -> list[ProposedVariable]:
    folded = fold(text)
    if match := _OTHER.search(folded):
        return [ProposedVariable(name=Quantity.OTHER, words=match.group())]
    found = []
    for quantity, pattern in VARIABLE_WORDS.items():
        if match := pattern.search(folded):
            # The pattern finds the start of a word, and the whole word is needed.
            start = folded.rfind(" ", 0, match.start()) + 1
            end = folded.find(" ", match.end())
            word = folded[start : end if end >= 0 else None]
            found.append(ProposedVariable(name=quantity, words=word))
    return found
